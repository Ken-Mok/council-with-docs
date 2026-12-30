"""Exchange Markdown between three cooperating advisers on one trusted account."""

import argparse
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import stat
import sys
import tempfile


GROUP = re.compile(r"proposals|challenges|replies|votes/v[1-9][0-9]*")
VERSION = re.compile(r"(verified-facts|synthesis)/v[1-9][0-9]*")
REQUIRES = {"challenges": "proposals/A", "verified-facts": "challenges/A",
            "replies": "verified-facts/v1", "synthesis": "replies/A"}


class CleanupInterrupted(ValueError):
    """A verified cleanup was interrupted before the run disappeared."""

    def __init__(self, runner_managed: bool):
        self.runner_managed = runner_managed
        super().__init__("cleanup interrupted, run close again")


def _temp_root():
    root = Path(os.environ.get("TMPDIR") or tempfile.gettempdir()).resolve(strict=True)
    if any(os.path.lexists(folder / ".git") for folder in (root, *root.parents)):
        raise ValueError("choose a temporary directory outside checkouts")
    if os.name == "nt":
        # Windows inherits access from the user's private temporary directory.
        local = os.environ.get("LOCALAPPDATA")
        if not local or not root.is_relative_to(Path(local).resolve(strict=True)):
            raise ValueError("use a private temporary directory under LOCALAPPDATA")
    elif os.name != "posix":
        raise OSError("unsupported platform")
    return root


def _private(path, directory=False):
    info = path.lstat()
    valid = stat.S_ISDIR(info.st_mode) if directory else (
        stat.S_ISREG(info.st_mode) and info.st_nlink == 1)
    if os.name == "posix":
        valid = valid and info.st_uid == os.getuid() and not info.st_mode & 0o077
    else:
        valid = valid and not info.st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT
    if not valid:
        raise ValueError("expected private owned files and directories without links")
    return info


def _identity(run):
    info = _private(run, True)
    return [str(run), info.st_dev, info.st_ino]


def _write_new(path, data):
    flags = os.O_CREAT | os.O_EXCL | os.O_WRONLY | getattr(os, "O_BINARY", 0)
    with os.fdopen(os.open(path, flags, 0o600), "wb") as stream:
        stream.write(data)
        stream.flush()
        os.fsync(stream.fileno())


def markdown_bytes(text: str) -> bytes:
    """Validate nonempty Markdown without changing any original UTF-8 bytes."""
    if not isinstance(text, str) or not text.replace("\ufeff", "").strip() or "\x00" in text:
        raise ValueError("expected nonempty UTF-8 Markdown")
    return text.encode("utf-8")


def _current(files):
    facts = synthesis = None
    for key in files:
        if key.startswith("verified-facts/"):
            facts, synthesis = key, None
        elif key.startswith("synthesis/"):
            synthesis = key
    return facts, synthesis


def _apply(files, event):
    """Replay one immutable receipt or one complete group release in issue order."""
    if not isinstance(event, str):
        raise ValueError("invalid exchange event")
    key, separator, digest = event.partition("@")
    group, _, seat = key.rpartition("/") if separator else (key, "", "")
    if group.startswith("votes/"):
        if _current(files)[1] != group.replace("votes/", "synthesis/", 1):
            raise ValueError("votes require the latest synthesis after the latest facts")
    if not separator:
        pending = [f".{group}/{label}" for label in "ABC"]
        if not GROUP.fullmatch(group) or not all(name in files for name in pending):
            raise ValueError("expected a complete pending group")
        for name in pending:
            files[name[1:]] = files.pop(name)
        return
    if not re.fullmatch("[0-9a-f]{64}", digest) or key in files or f".{key}" in files:
        raise ValueError("invalid receipt or duplicate submission")
    if group in REQUIRES and REQUIRES[group] not in files:
        raise ValueError(f"finish {REQUIRES[group].split('/')[0]} first")
    if key == "brief" and not files:
        name = key
    elif GROUP.fullmatch(group) and seat in ("A", "B", "C"):
        name = f".{key}"
    elif VERSION.fullmatch(key):
        next_version = 1 + sum(k.startswith(group + "/") for k in files)
        if seat != f"v{next_version}":
            raise ValueError(f"expected {group}/v{next_version}")
        name = key
    else:
        raise ValueError("expected GROUP/SEAT, verified-facts/vN or synthesis/vN")
    files[name] = event
    return name


def _layout(run, files):
    paths = {run / "votes": True, run / ".votes": True}
    for name in files:
        path = run / f"{name}.md"
        if path.parent != run:
            paths[path.parent] = True
        paths[path] = False
    return paths


def _inspect(run, layout, scratch):
    """Check every entry before repairing an interrupted change or deleting anything."""
    internal = {run / ".lock": False, run / ".council": False, scratch: False}
    allowed = layout | internal
    entries = set()
    folders = [run]
    while folders:
        for path in folders.pop().iterdir():
            if path not in allowed:
                raise ValueError("unexpected entry in the exchange")
            _private(path, allowed[path])
            if allowed[path]:
                folders.append(path)
            entries.add(path)
    return entries - internal.keys()


class _Store:
    def __init__(self, run, nonce, lock):
        self.run, self.nonce, self.lock = run, nonce, lock
        self.scratch = run / f".writing-{nonce}"
        self.marker = run / ".council"

    def _receipt(self, key, text):
        data = os.fsencode(self.run) + f"\0{self.nonce}\0{key}\0".encode() + markdown_bytes(text)
        return f"{key}@{hashlib.sha256(data).hexdigest()}"

    def _replace(self, target, data):
        try:
            _write_new(self.scratch, data)
            if target != self.marker and os.path.lexists(target):
                raise ValueError("document already exists")
            os.replace(self.scratch, target)
        finally:
            self.scratch.unlink(missing_ok=True)

    def _checksum(self, record):
        # Detect an accidental change to the journal or its associated lock.
        try:
            data = json.dumps(record, allow_nan=False).encode()
        except TypeError as error:
            raise ValueError("expected JSON runner metadata") from error
        return hashlib.sha256(self.nonce.encode() + data).hexdigest()

    def _save(self, intent=None):
        record = {"run": _identity(self.run), "events": self.events,
                  "intent": intent, "state": self.state}
        record["checksum"] = self._checksum(record)
        self._replace(self.marker, json.dumps(record).encode())

    def _refresh(self, recover=True, closing=False):
        if self.lock.closed:
            raise ValueError("run lock has expired")
        _private(self.marker)
        record = json.loads(self.marker.read_bytes())
        if not isinstance(record, dict):
            raise ValueError("invalid exchange journal")
        checksum = record.pop("checksum", None)
        if (checksum != self._checksum(record) or set(record) != {"run", "events", "intent", "state"}
                or record["run"] != _identity(self.run) or not isinstance(record["events"], list)
                or record["state"] is not None and not isinstance(record["state"], dict)):
            raise ValueError("unrecognized exchange")
        self.events, self.state = record["events"], record["state"]
        intent = record["intent"]
        if not recover and intent != "close" and (intent is not None or os.path.lexists(self.scratch)):
            raise ValueError("reconcile the interrupted operation with status before voting")

        self.files = {}
        for event in self.events:
            _apply(self.files, event)
        if "brief" not in self.files:
            raise ValueError("missing brief")
        # An intent records the exact expected effect before the atomic rename.
        # The actual tree determines whether the operation committed.
        proposed = self.files.copy()
        if intent is not None and intent != "close":
            _apply(proposed, intent)
        before, after = _layout(self.run, self.files), _layout(self.run, proposed)
        entries = _inspect(self.run, before | after, self.scratch)
        empty = set()
        if intent != "close":
            if entries == after.keys() and intent is not None:
                self.events.append(intent)
                self.files = proposed
            else:
                if intent and "@" in intent:
                    empty = {path for path in entries - before.keys() if after.get(path)}
                if entries - empty != before.keys():
                    raise ValueError("unexpected or missing documents")
        self.texts = {}
        for name, token in self.files.items():
            path = self.run / f"{name}.md"
            if intent == "close" and path not in entries:
                continue
            text = path.read_bytes().decode("utf-8")
            if token != self._receipt(name.removeprefix("."), text):
                raise ValueError("document changed since submission")
            self.texts[name] = text
        if intent == "close" and not closing:
            managed = self.state is not None and self.state.get("can_close") is True
            raise CleanupInterrupted(runner_managed=managed)
        if recover:
            self.scratch.unlink(missing_ok=True)
            for folder in empty:
                folder.rmdir()
            if intent is not None and intent != "close":
                self._save()
        return entries - empty

    def documents(self) -> dict[str, str]:
        self._refresh()
        return self.texts.copy()

    def receipts(self) -> dict[str, str]:
        self._refresh()
        return self.files.copy()

    def load_state(self) -> dict | None:
        self._refresh()
        return self.state

    def save_state(self, state: dict) -> None:
        self._refresh()
        if not isinstance(state, dict):
            raise ValueError("expected a runner state object")
        self.state = state
        self._save()

    def put(self, key: str, text: str) -> str:
        self._refresh()
        token = self._receipt(key, text)
        name = _apply(self.files.copy(), token)
        target = self.run / f"{name}.md"
        self._save(intent=token)
        target.parent.mkdir(mode=0o700, exist_ok=True)
        self._replace(target, text.encode("utf-8"))
        self._refresh()
        return token

    def release(self, group: str, receipts: list[str]) -> None:
        self._refresh()
        if not GROUP.fullmatch(group):
            raise ValueError("unknown release group")
        _apply(self.files.copy(), group)
        if receipts != [self.files[f".{group}/{seat}"] for seat in "ABC"]:
            raise ValueError("expected exact current receipts in A, B, C order")
        self._save(intent=group)
        (self.run / f".{group}").rename(self.run / group)
        self._refresh()

    def check(self, facts_receipt: str, synthesis_receipt: str) -> None:
        self._refresh(recover=False)
        facts, synthesis = _current(self.files)
        if (not synthesis or facts_receipt != self.files[facts]
                or synthesis_receipt != self.files[synthesis]):
            raise ValueError("expected the latest facts and a synthesis written after them")


def create(brief: str) -> Path:
    root = _temp_root()
    data = markdown_bytes(brief)
    run = Path(tempfile.mkdtemp(prefix="council-", dir=root))
    try:
        _private(run, True)
        _write_new(run / ".lock", secrets.token_hex(16).encode())
        with locked(run) as store:
            _write_new(run / "brief.md", data)
            for folder in ("votes", ".votes"):
                (run / folder).mkdir(mode=0o700)
            store.events, store.state = [store._receipt("brief", brief)], None
            store._save()
            store._refresh()
        return run
    except BaseException:
        for name in (".lock", "brief.md", ".council"):
            (run / name).unlink(missing_ok=True)
        for name in ("votes", ".votes"):
            if (run / name).exists():
                (run / name).rmdir()
        run.rmdir()
        raise


@contextmanager
def locked(run: Path):
    """Hold an OS lock across all reads, decisions and writes in one operation."""
    if run.parent != _temp_root() or not run.name.startswith("council-"):
        raise ValueError("use the absolute run directory returned by init")
    _private(run, True)
    lock = run / ".lock"
    _private(lock)
    with lock.open("r+b") as stream:
        if os.name == "nt":
            import msvcrt
            msvcrt.locking(stream.fileno(), msvcrt.LK_LOCK, 1)
        else:
            import fcntl
            fcntl.flock(stream, fcntl.LOCK_EX)
        nonce = stream.read().decode("ascii")
        if not re.fullmatch("[0-9a-f]{32}", nonce):
            raise ValueError("invalid lock file")
        yield _Store(run, nonce, stream)


def close(run: Path) -> None:
    with locked(run) as store:
        entries = store._refresh(closing=True)
        if store.state is not None and store.state.get("can_close") is not True:
            raise ValueError("runner has not confirmed that cleanup is safe")
        store._save(intent="close")
        paths = _layout(run, store.files)
        for path in sorted(entries, key=lambda item: len(item.parts), reverse=True):
            if paths[path]:
                path.rmdir()
            else:
                path.unlink()
        store.marker.unlink()
    # Windows cannot remove an open lock file. Waiters must recheck the marker.
    (run / ".lock").unlink()
    run.rmdir()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("init", help="read a brief on stdin and print the run directory")
    put = commands.add_parser("put", help="submit Markdown from stdin and print its receipt")
    release = commands.add_parser("release", help="release a group with A, B, C receipts")
    check = commands.add_parser("check", help="check the exact current pair before and after voting")
    status = commands.add_parser("status", help="show pending and released receipts as JSON")
    cleanup = commands.add_parser("close", help="delete only a verified run")
    for command in (put, release, check, status, cleanup):
        command.add_argument("run", type=Path, metavar="RUN")
    put.add_argument("key", metavar="KEY")
    release.add_argument("group", metavar="GROUP")
    release.add_argument("receipts", nargs=3, metavar="RECEIPT")
    check.add_argument("facts", metavar="FACT_RECEIPT")
    check.add_argument("synthesis", metavar="SYNTHESIS_RECEIPT")
    args = parser.parse_args()
    if args.command in ("init", "put"):
        text = sys.stdin.buffer.read().decode("utf-8")
    if args.command == "init":
        print(create(text))
    elif args.command == "close":
        close(args.run)
    else:
        with locked(args.run) as store:
            if args.command == "check":
                store.check(args.facts, args.synthesis)
            elif args.command == "status":
                print(json.dumps(store.receipts()))
            elif store.load_state() is not None:
                raise ValueError("use the runner to change this exchange")
            elif args.command == "put":
                print(store.put(args.key, text))
            else:
                store.release(args.group, args.receipts)


if __name__ == "__main__":
    try:
        main()
    except (ValueError, OSError) as error:
        sys.exit(f"exchange failed. {error}")
