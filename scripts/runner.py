"""Chair-controlled, resumable three-seat council. Each dispatch runs one group."""

import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
import json
from pathlib import Path
import signal
import sys
from threading import Event
import uuid

if __name__ == "__main__":
    # A project-local installation should not leave caches beside its helper scripts.
    sys.dont_write_bytecode = True

import exchange
import prompts
import providers


SEATS = tuple(prompts.PERSPECTIVES)
POSITIONS = ("support", "accept with reservations", "object")
MAX_SYNTHESIS = 3  # Initial version plus two revisions.
INVALID_REPLY = "invalid reply, verify original"


def require(condition, message):
    if not condition:
        raise ValueError(message)


def unique_fields(pairs):
    result = dict(pairs)
    require(len(result) == len(pairs), "duplicate configuration field")
    return result


def label(value):
    require(isinstance(value, str) and value.strip() and value.isprintable()
            and len(value) <= 100, "expected a short one-line label")
    return value


def configuration(path):
    panel = json.loads(path.read_bytes().decode(), object_pairs_hook=unique_fields)
    require(isinstance(panel, dict) and panel.keys() <= {"seats", "language", "timeout"},
            "expected panel configuration")
    seats = panel.get("seats")
    require(isinstance(seats, dict) and seats.keys() == set(SEATS), "configure exactly A, B, C")
    for key, seat in seats.items():
        require(isinstance(seat, dict) and {"provider", "model"} <= seat.keys()
                <= {"name", "provider", "model"}, f"configure provider and model for seat {key}")
        require(isinstance(seat["provider"], str) and seat["provider"] in providers.PROVIDERS,
                f"unknown provider for seat {key}")
        providers.validate_model(seat["model"])
        label(seat.setdefault("name", key))
    label(panel.setdefault("language", "English"))
    timeout = panel.setdefault("timeout", 300)
    require(type(timeout) is int and 1 <= timeout <= 86400, "invalid timeout in seconds")
    return panel


def markdown():
    text = sys.stdin.buffer.read().decode()
    exchange.markdown_bytes(text)
    return text


def check_header(text, *lines):
    content = text.splitlines()
    body = content[len(lines):]
    require(content[:len(lines)] == list(lines),
            "expected exact opening lines followed by Markdown: " + " / ".join(lines))
    exchange.markdown_bytes("\n".join(body))
    fields = tuple(line.partition(":")[0].lower() + ":" for line in lines)
    require(not any(line.strip().lower().startswith(fields) for line in body),
            "duplicate protocol field")


def position(text, facts, synthesis):
    lines = text.splitlines()
    require(len(lines) >= 3 and lines[2] in {f"Position: {p}" for p in POSITIONS},
            "expected one explicit position")
    check_header(text, f"Synthesis: {synthesis}", f"Facts: {facts}", lines[2])
    return lines[2].removeprefix("Position: ")


def version(documents, section):
    return sum(key.startswith(section + "/v") for key in documents)


def usage(calls):
    reports = [call["usage"] for call in calls if call.get("usage")]
    metrics = sorted({metric for report in reports for metric in report})
    return {
        "attempts": len(calls),
        "reported": len(reports),
        "unknown": len(calls) - len(reports),
        "totals": {key: sum(report.get(key, 0) for report in reports) for key in metrics},
        "coverage": {key: sum(key in report for report in reports) for key in metrics},
    }


class Council:
    """Exchange receipts establish document identity. The journal records dispatch outcomes."""

    def __init__(self, store):
        self.store = store
        self.state = store.load_state()
        require(self.state and self.state.get("schema") == 1, "expected a runner-managed council")
        self.panel = self.state["panel"]
        self.calls = self.state["calls"]
        self.docs = store.documents()
        self.receipts = store.receipts()
        self.f = version(self.docs, "verified-facts")
        self.v = version(self.docs, "synthesis")
        self.facts = f"verified-facts/v{self.f}" if self.f else None
        self.synthesis = f"synthesis/v{self.v}" if self.v else None
        self.group = self.phase()
        self.current = {call["seat"]: call for call in self.calls if call["group"] == self.group}
        self.invalid = {}
        if self.group.startswith("votes/"):
            for seat in SEATS:
                key = f".{self.group}/{seat}"
                if key in self.docs:
                    try:
                        position(self.docs[key], self.facts, self.synthesis)
                    except ValueError as error:
                        self.invalid[seat] = str(error)

    def phase(self):
        if self.state.get("abandoned"):
            return "abandoned"
        for group in ("proposals", "challenges"):
            if f"{group}/A" not in self.docs:
                return group
        if not self.facts:
            return "facts"
        if "replies/A" not in self.docs:
            return "replies"
        if not self.synthesis or self.docs[self.synthesis].splitlines()[0] != f"Facts: {self.facts}":
            return "synthesis" if self.v < MAX_SYNTHESIS else "limit"
        return "complete" if f"votes/v{self.v}/A" in self.docs else f"votes/v{self.v}"

    def verify_vote_inputs(self):
        base = f"synthesis/v{self.v - 1}" if self.v > 1 else "none"
        check_header(self.docs[self.synthesis], f"Facts: {self.facts}", f"Base: {base}")
        self.store.check(self.receipts[self.facts], self.receipts[self.synthesis])

    def next_action(self):
        if self.state["can_close"]:
            return "close RUN"
        actions = {"saved": "recover RUN", "blocked": "abandon RUN --confirm",
                   "held": "recover RUN {seat} --session UUID < original.md"}
        for status, action in actions.items():
            for seat, call in self.current.items():
                if call["status"] == status:
                    return action.format(seat=seat)
        if self.invalid:
            return "synthesis RUN < synthesis.md" if self.v < MAX_SYNTHESIS else "abandon RUN --confirm"
        if self.group in ("complete", "limit"):
            return "close RUN"
        if self.group in ("facts", "synthesis"):
            return f"{self.group} RUN < {self.group}.md"
        if self.current and all(call["status"] == "recorded" for call in self.current.values()):
            return f"release RUN {self.group}"
        return "step RUN --dispatch"

    def status(self):
        seats = {}
        for seat, settings in self.panel["seats"].items():
            history = [c for c in self.calls if c["seat"] == seat]
            current = self.current.get(seat, {})
            last = history[-1] if history else {}
            seats[seat] = {
                **settings, "session": self.session(seat), "reported_model": last.get("model"),
                "model_verified": bool(last.get("model") and last["model"] == settings["model"]),
                "usage": usage(history), "status": current.get("status"), "task": current.get("task"),
                "error": current.get("error"),
            }
            if seat in self.invalid:
                seats[seat].update(status="invalid", error=self.invalid[seat])
        positions = {}
        if self.group == "complete":
            positions = {s: position(self.docs[f"votes/v{self.v}/{s}"], self.facts, self.synthesis)
                         for s in SEATS}
        return {
            "group": self.group, "next": self.next_action(), "seats": seats,
            "language": self.panel["language"], "timeout": self.panel["timeout"],
            "facts": self.facts, "synthesis": self.synthesis, "receipts": self.receipts,
            "positions": positions,
            "usage": usage(self.calls),
        }

    def session(self, seat):
        return next((c["session"] for c in reversed(self.calls)
                     if c["seat"] == seat and c.get("session")), None)

    def previous_usage(self, seat):
        if self.panel["seats"][seat]["provider"] == "claude" or self.session(seat) is None:
            return None
        # Codex and Copilot may report cumulative session totals. Never guess a missing baseline.
        prior = usage([c for c in self.calls if c["seat"] == seat and c["status"] == "recorded"])
        return {key: count for key, count in prior["totals"].items()
                if prior["coverage"][key] == prior["attempts"]}

    def accept(self, call, session, text, model=None, metrics=None):
        seat = call["seat"]
        config = self.panel["seats"][seat]
        if metrics is not None:
            call.update(model=model, usage=metrics)
        providers.validate_session(session)
        require(self.session(seat) in (None, session), "session mismatch")
        # A completed call binds its session even when the body cannot be used.
        call["session"] = session
        for previous in self.calls:
            other = previous["seat"]
            if (other != seat and self.panel["seats"][other]["provider"] == config["provider"]
                    and previous.get("session", "").lower() == session.lower()):
                if previous["status"] == "held":
                    previous.update(status="blocked", error="duplicate provider session")
                raise ValueError("another seat already uses this session")
        if model and config["model"] and config["model"] != model:
            call.update(status="blocked", error="reported model differs from requested model")
            return
        if text is None:
            call.update(status="held", error=INVALID_REPLY)
            return
        exchange.markdown_bytes(text)
        call.update(status="saved", text=text)
        call.pop("error", None)

    def store_saved(self):
        # After a crash, compare the exact destination before any local write.
        for call in self.calls:
            if call["status"] != "saved":
                continue
            key = f"{call['group']}/{call['seat']}"
            target = "." + key
            if target in self.docs:
                require(self.docs[target] == call["text"], "conflicting draft on disk")
            else:
                require(key not in self.docs, "draft already released")
                try:
                    exchange.markdown_bytes(call.get("text"))
                except ValueError:
                    call.update(status="held", error=INVALID_REPLY)
                    continue
                self.store.put(key, call["text"])
            del call["text"]
            call["status"] = "recorded"
        self.store.save_state(self.state)

    def recover(self, seat, session):
        if seat is None:
            require(not session and any(c["status"] == "saved" for c in self.calls),
                    "no saved local results to reconcile")
        else:
            call = self.current.get(seat)
            require(call and call["status"] == "held" and session, "expected held seat and session")
            self.accept(call, session, markdown())
            self.store.save_state(self.state)
        self.store_saved()

    def retry(self, seat):
        call = self.current.get(seat)
        require(call and call["status"] == "held", "only a held seat may be retried")
        require(not call.get("session"), "a result has already been received")
        require(not call.get("retry"), "retry limit reached")
        call.update(status="queued", error=None)
        self.store.save_state(self.state)

    def collect(self, call, future):
        try:
            result = future.result()
        except providers.InvalidReply as delivered:
            self.accept(call, delivered.session, None, delivered.model, delivered.usage)
        else:
            self.accept(call, result.session, result.text, result.model, result.usage)

    def dispatch(self):
        require(self.next_action() == "step RUN --dispatch", "dispatch unavailable, check status")
        if self.group.startswith("votes/"):
            self.verify_vote_inputs()
        targets = [s for s in SEATS if self.current.get(s, {}).get("status") != "recorded"]
        for seat in targets:
            providers.resolve(self.panel["seats"][seat]["provider"])

        cancelled = Event()
        for sig in (signal.SIGTERM, signal.SIGINT):
            signal.signal(sig, lambda *_: cancelled.set())
        requests = []
        for seat in targets:
            previous = self.current.get(seat)
            if previous:
                previous["status"] = "undelivered"
            call = {
                "group": self.group, "seat": seat, "status": "held", "retry": bool(previous),
                "error": "dispatch interrupted or delivery unknown",
                "task": previous["task"] if previous else str(uuid.uuid4()),
                "inputs": prompts.inputs_for(self.group, seat, self.facts, self.docs, self.calls),
            }
            text = prompts.prompt(call, self.panel["language"], self.docs, self.facts, self.synthesis)
            requests.append((call, text))
            self.calls.append(call)
        self.store.save_state(self.state)  # Never launch until all possible sends are journaled.
        with ThreadPoolExecutor(max_workers=len(requests)) as pool:
            futures = {}
            for call, text in requests:
                settings = self.panel["seats"][call["seat"]]
                future = pool.submit(providers.invoke, settings["provider"], text,
                                     session=self.session(call["seat"]), model=settings["model"],
                                     timeout=self.panel["timeout"], cancelled=cancelled,
                                     previous_usage=self.previous_usage(call["seat"]))
                futures[future] = call
            for future in as_completed(futures):
                call = futures[future]
                try:
                    self.collect(call, future)
                except providers.SessionMismatch as error:
                    call.update(status="blocked", error=str(error))
                except providers.ProviderError as error:
                    call["error"] = str(error)
                except ValueError:
                    call.update(status="blocked", error="session or output mismatch")
                except Exception:
                    call["error"] = "provider failed, delivery unknown"
                self.store.save_state(self.state)
        self.store_saved()
        require(all(call["status"] == "recorded" for call, _ in requests),
                "dispatch incomplete, inspect status before recovery")

    def release(self, group):
        require(self.next_action() == f"release RUN {group}", "group is stale or incomplete")
        if group.startswith("votes/"):
            self.verify_vote_inputs()
        self.store.release(group, [self.receipts[f".{group}/{s}"] for s in SEATS])

    def chair_document(self, kind):
        # A queued retry has confirmed non-delivery. A revision supersedes that old vote.
        require(all(c["status"] in ("recorded", "queued") for c in self.current.values()),
                "resolve delivery before changing inputs")
        can_revise = self.group in ("synthesis", "complete") or self.group.startswith("votes/")
        if kind == "facts":
            require(can_revise or self.group == "facts" or (self.group == "replies" and not self.current),
                    "facts unavailable at this stage")
            text = markdown()
            require(text != self.docs.get(self.facts), "facts already recorded")
            self.store.put(f"verified-facts/v{self.f + 1}", text)
        else:
            require(can_revise and self.v < MAX_SYNTHESIS, "synthesis unavailable or limit reached")
            text = markdown()
            check_header(text, f"Facts: {self.facts}", f"Base: {self.synthesis or 'none'}")
            self.store.put(f"synthesis/v{self.v + 1}", text)

    def execute(self, args):
        action = args.command
        if action == "close":
            require(self.group in ("abandoned", "complete", "limit"), "finish or abandon first")
            self.state["can_close"] = True
            self.store.save_state(self.state)
            return
        require(not self.state["can_close"], "council closed for further work")
        if action == "abandon":
            self.state.update(abandoned=True, can_close=True)
            self.store.save_state(self.state)
        elif action == "step":
            self.dispatch()
        elif action == "release":
            self.release(args.group)
        elif action == "recover":
            self.recover(args.seat, args.session)
        elif action == "retry":
            self.retry(args.seat)
        else:
            self.chair_document(action)


def compact_status(report):
    # Full diagnostics may include a pending vote. Expose only fixed summaries here.
    errors = {"held": "delivery unknown", "blocked": "provider mismatch",
              "invalid": "invalid vote", "saved": None, "queued": None}
    summary = {key: report[key] for key in ("group", "next", "facts", "synthesis", "positions")}
    problems = {}
    for seat, details in report["seats"].items():
        status = details["status"]
        if status in errors:
            message = INVALID_REPLY if details["error"] == INVALID_REPLY else errors[status]
            problems[seat] = {"status": status, "error": message}
    return {**summary, "problems": problems}


def arguments():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--compact", action="store_true",
                        help="Show only progress, current versions, positions and seat problems.")
    commands = parser.add_subparsers(dest="command", required=True)
    descriptions = {
        "init": "Create a private run from panel JSON and a Markdown brief without sending data.",
        "status": "Show the next action, receipts, sessions, votes and usage as JSON.",
        "step": "Send one approved group to the configured CLIs. This can incur charges.",
        "release": "Approve all three reviewed drafts together for the named group.",
        "facts": "Record chair-verified Markdown from stdin and invalidate older votes.",
        "synthesis": "Read Markdown with exact Facts and Base lines from stdin.",
        "recover": "Reconcile saved writes, or supply a held seat's verified original via stdin.",
        "retry": "Queue one confirmed undelivered call. Dispatch separately with step.",
        "abandon": "End without a decision after confirming all external activity has stopped.",
        "close": "Remove the verified exchange after completion, abandonment or the revision limit.",
    }
    for name, help_text in descriptions.items():
        sub = commands.add_parser(name, description=help_text, help=help_text, allow_abbrev=False)
        if name == "init":
            sub.add_argument("--config", required=True, type=Path)
            sub.add_argument("--brief", required=True, type=Path)
            continue
        sub.add_argument("run", type=Path, metavar="RUN", help="absolute directory returned by init")
        if name == "release":
            sub.add_argument("group", help="proposals, challenges, replies or votes/vN")
        elif name == "step":
            sub.add_argument("--dispatch", required=True, action="store_true")
        elif name == "recover":
            sub.add_argument("seat", nargs="?", choices=SEATS)
            sub.add_argument("--session", metavar="UUID", help="required with a held seat")
        elif name == "retry":
            sub.add_argument("seat", choices=SEATS)
            sub.add_argument("--confirmed-undelivered", required=True, action="store_true")
        elif name == "abandon":
            sub.add_argument("--confirm", required=True, action="store_true")
    return parser.parse_args()


def main():
    args = arguments()
    if args.command == "init":
        panel = configuration(args.config)
        run = exchange.create(args.brief.read_bytes().decode())
        try:
            with exchange.locked(run) as store:
                store.save_state({"schema": 1, "panel": panel, "calls": [], "can_close": False})
        except (ValueError, OSError):
            print(f"initialization interrupted, inspect {run}", file=sys.stderr)
            raise
        print(run)
        return
    try:
        with exchange.locked(args.run) as store:
            if args.command != "status":
                Council(store).execute(args)
            if args.command != "close":
                report = Council(store).status()
                if args.compact:
                    print(json.dumps(compact_status(report), separators=(",", ":")))
                else:
                    print(json.dumps(report, ensure_ascii=False))
    except exchange.CleanupInterrupted as error:
        if args.command != "close" or not error.runner_managed:
            raise
    if args.command == "close":
        exchange.close(args.run)


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError) as error:
        sys.exit(f"runner: {error}")
