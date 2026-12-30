"""Exercise the public API and the manual chair's CLI without any provider."""

from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "exchange.py"
sys.path.insert(0, str(SCRIPT.parent))
import exchange

BRIEF = "# Brief\r\n\r\n點樣驗證？\n"
ERROR = (ValueError, OSError)


class ExchangeTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="council test ")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.repo = self.root / "project"
        (self.repo / ".git").mkdir(parents=True)
        env = patch.dict(os.environ, TMPDIR=str(self.root))
        env.start()
        self.addCleanup(env.stop)
        self.run_dir = exchange.create(BRIEF)

    def invoke(self, *args, body=b""):
        return subprocess.run([sys.executable, "-B", SCRIPT, *args], cwd=self.repo,
                              input=body, capture_output=True, timeout=15)

    def cli(self, *args, body=b"", ok=True):
        result = self.invoke(*args, body=body)
        self.assertEqual(result.returncode == 0, ok, result.stderr)
        if not ok:
            self.assertFalse(result.stdout)
            self.assertTrue(result.stderr)
            self.assertNotIn(b"Traceback", result.stderr)
        return result.stdout.decode().strip()

    def submit(self, store, group):
        receipts = [store.put(f"{group}/{seat}", BRIEF) for seat in "ABC"]
        self.assertEqual(len(set(receipts)), 3)
        self.assertFalse((self.run_dir / group).exists())
        for seat, receipt in zip("ABC", receipts):
            key = f".{group}/{seat}"
            self.assertEqual(store.receipts()[key], receipt)
            self.assertEqual(store.documents()[key], BRIEF)
        return receipts

    def publish(self, store, group):
        receipts = self.submit(store, group)
        store.release(group, receipts)
        for seat, receipt in zip("ABC", receipts):
            self.assertEqual(store.receipts()[f"{group}/{seat}"], receipt)
        self.assertFalse((self.run_dir / f".{group}").exists())
        self.assertRaises(ValueError, store.release, group, receipts)
        self.assertRaises(ValueError, store.put, f"{group}/A", "duplicate")

    def prepare_vote(self, store):
        self.publish(store, "proposals")
        self.publish(store, "challenges")
        facts = store.put("verified-facts/v1", BRIEF)
        self.publish(store, "replies")
        return facts, store.put("synthesis/v1", BRIEF)

    def test_manual_cli_preserves_bytes_and_discloses_only_receipts(self):
        run = Path(self.cli("init", body=BRIEF.encode()))
        self.assertEqual(run.parent, self.root)
        self.assertEqual((run / "brief.md").read_bytes(), BRIEF.encode())
        for group in ("proposals", "challenges", "replies", "votes/v1"):
            if group == "replies":
                facts = self.cli("put", run, "verified-facts/v1", body=b"facts")
            if group == "votes/v1":
                synth = self.cli("put", run, "synthesis/v1", body=b"recommendation")
                self.cli("check", run, facts, synth)
            receipts = [self.cli("put", run, f"{group}/{seat}", body=BRIEF.encode())
                        for seat in "ABC"]
            pending = self.cli("status", run)
            self.assertNotIn("Brief", pending)
            self.assertEqual(json.loads(pending)[f".{group}/A"], receipts[0])
            self.cli("release", run, group, *receipts)
            self.assertEqual((run / group / "A.md").read_bytes(), BRIEF.encode())
            self.assertEqual(json.loads(self.cli("status", run))[f"{group}/A"], receipts[0])
        self.cli("check", run, facts, synth)
        self.cli("check", run, synth, facts, ok=False)
        if os.name == "posix":
            for path in [run, *run.rglob("*")]:
                self.assertFalse(path.stat().st_mode & 0o077, path)
        self.cli("close", run)
        self.assertFalse(run.exists())
        self.assertEqual(list(self.repo.iterdir()), [self.repo / ".git"])

    def test_phase_gates_consecutive_versions_and_invalid_keys(self):
        with exchange.locked(self.run_dir) as store:
            for key in ("brief", ".proposals/A", "proposals/X", "proposals/A.md", "../outside",
                        "challenges/A", "verified-facts/v1", "replies/B", "synthesis/v1",
                        "votes/A", "votes/v1/C", "votes/v01/A"):
                self.assertRaises(ValueError, store.put, key, BRIEF)
            self.publish(store, "proposals")
            self.assertRaises(ValueError, store.put, "verified-facts/v1", BRIEF)
            self.publish(store, "challenges")
            self.assertRaises(ValueError, store.put, "replies/A", BRIEF)
            for version in ("v0", "v01", "v2"):
                self.assertRaises(ValueError, store.put, f"verified-facts/{version}", BRIEF)
            store.put("verified-facts/v1", BRIEF)
            self.assertRaises(ValueError, store.put, "synthesis/v1", BRIEF)
            self.publish(store, "replies")
            self.assertRaises(ValueError, store.put, "votes/v1/A", BRIEF)
            store.put("synthesis/v1", BRIEF)
            for key in ("synthesis/v1", "synthesis/v3", "verified-facts/v1", "votes/v2/A"):
                self.assertRaises(ValueError, store.put, key, BRIEF)

    def test_check_and_vote_release_follow_latest_exact_pair(self):
        with exchange.locked(self.run_dir) as store:
            facts, synth = self.prepare_vote(store)
            store.check(facts, synth)
            votes = self.submit(store, "votes/v1")
            new_facts = store.put("verified-facts/v2", "more")
            for old in (facts, new_facts):
                self.assertRaises(ValueError, store.check, old, synth)
            self.assertRaises(ValueError, store.release, "votes/v1", votes)
            second = store.put("synthesis/v2", "changed")
            self.assertRaises(ValueError, store.check, facts, second)
            self.assertRaises(ValueError, store.release, "votes/v1", votes)
            store.check(new_facts, second)
            self.publish(store, "votes/v2")
            store.check(new_facts, second)
            third = store.put("synthesis/v3", "changed again")
            self.assertRaises(ValueError, store.check, new_facts, second)
            self.publish(store, "votes/v3")
            store.check(new_facts, third)
            self.assertEqual(store.receipts()[".votes/v1/A"], votes[0])
        exchange.close(self.run_dir)

    def test_release_needs_all_and_only_matching_receipts(self):
        with exchange.locked(exchange.create(BRIEF)) as other:
            foreign = other.put("proposals/A", BRIEF)
        with exchange.locked(self.run_dir) as store:
            a = store.put("proposals/A", BRIEF)
            self.assertRaises(ValueError, store.release, "proposals", [a, None, None])
            self.assertRaises(ValueError, store.put, "proposals/A", BRIEF)
            b = store.put("proposals/B", BRIEF)
            c = store.put("proposals/C", BRIEF)
            for wrong in ([a, b], [a, b, b], [b, a, c], [a, b, c, c], [foreign, b, c]):
                self.assertRaises(ValueError, store.release, "proposals", wrong)
            self.assertRaises(ValueError, store.release, "../outside", [a, b, c])
            self.assertFalse((self.run_dir / "proposals").exists())
            store.release("proposals", [a, b, c])

    def test_markdown_is_nonempty_and_utf8(self):
        for body in (b"", b" \t\n", b"\xff", b"\xef\xbb\xbf\n", b"a\x00b"):
            self.cli("init", body=body, ok=False)
            self.cli("put", self.run_dir, "proposals/A", body=body, ok=False)
        self.assertEqual(set(self.root.iterdir()), {self.repo, self.run_dir})

    def test_competing_processes_accept_one_submission_per_seat(self):
        with ThreadPoolExecutor(max_workers=4) as pool:
            writes = [pool.submit(self.invoke, "put", self.run_dir, f"proposals/{seat}", body=body)
                      for seat, body in zip("AABC", (b"one", b"two", b"three", b"four"))]
        results = [w.result() for w in writes]
        accepted = [r.stdout.strip().decode() for r in results if r.returncode == 0]
        self.assertEqual(len(accepted), 3)
        self.cli("release", self.run_dir, "proposals", *accepted)
        expected = b"one" if results[0].returncode == 0 else b"two"
        self.assertEqual((self.run_dir / "proposals/A.md").read_bytes(), expected)

    def test_runner_state_is_private_atomic_and_holds_manual_changes(self):
        state = {"operation": "private task identifier", "can_close": False}
        with exchange.locked(self.run_dir) as store:
            self.assertIsNone(store.load_state())
            store.save_state(state)
            with patch("os.replace", side_effect=OSError("disk full")):
                self.assertRaises(OSError, store.save_state, {"can_close": True})
            self.assertEqual(store.load_state(), state)
            self.assertEqual(store.documents(), {"brief": BRIEF})
            receipts = self.submit(store, "proposals")
        self.assertNotIn("identifier", self.cli("status", self.run_dir))
        self.cli("release", self.run_dir, "proposals", *receipts, ok=False)
        self.cli("close", self.run_dir, ok=False)
        with exchange.locked(self.run_dir) as store:
            self.assertEqual(store.load_state(), state)
            store.release("proposals", receipts)
            store.save_state({})
        self.cli("put", self.run_dir, "challenges/A", body=b"manual", ok=False)
        self.assertRaises(ValueError, exchange.close, self.run_dir)
        with exchange.locked(self.run_dir) as store:
            store.save_state({"can_close": True})
        exchange.close(self.run_dir)
        self.assertFalse(self.run_dir.exists())

    def test_content_changes_and_unknown_paths_hold_operations(self):
        run = self.run_dir
        with exchange.locked(run) as store:
            receipts = self.submit(store, "proposals")
            path = run / ".proposals/C.md"
            path.write_bytes(BRIEF.replace("\r\n", "\n").encode())
            self.assertRaises(ValueError, store.release, "proposals", receipts)
        self.assertRaises(ERROR, exchange.close, run)
        path.write_bytes(BRIEF.encode())
        for extra in (run / "personal", run / ".proposals/D.md"):
            extra.write_bytes(b"preserve")
            self.assertRaises(ERROR, exchange.close, run)
            self.assertEqual(extra.read_bytes(), b"preserve")
            self.assertEqual(path.read_bytes(), BRIEF.encode())
            extra.unlink()
        path.unlink()
        self.assertRaises(ERROR, exchange.close, run)
        self.assertTrue((run / "brief.md").is_file())

    def test_refuse_checkout_roots_copies_and_path_aliases(self):
        run = self.run_dir
        with patch.dict(os.environ, TMPDIR=str(self.repo)):
            self.assertRaises(ValueError, exchange.create, BRIEF)
        copy = self.root / "council-copied"
        shutil.copytree(run, copy)
        for path in (self.repo, self.root, copy, self.repo / ".." / run.name):
            self.assertRaises(ERROR, exchange.close, path)
        self.assertEqual((copy / "brief.md").read_bytes(), BRIEF.encode())

    @unittest.skipUnless(os.name == "posix", "POSIX permissions and link creation")
    def test_links_and_foreign_permissions_hold_writes_and_cleanup(self):
        run = self.run_dir
        run.chmod(0o755)
        self.assertRaises(ValueError, exchange.close, run)
        run.chmod(0o700)
        stage = run / ".proposals"
        stage.symlink_to(self.repo, target_is_directory=True)
        self.cli("put", run, "proposals/A", body=b"secret", ok=False)
        self.assertFalse((self.repo / "A.md").exists())
        stage.unlink()
        for path in list(run.iterdir()):
            if path.is_file():
                target = self.root / path.name
                path.rename(target)
                path.symlink_to(target)
                self.assertRaises(ERROR, exchange.close, run)
                path.unlink()
                target.rename(path)
        os.link(run / "brief.md", self.root / "hardlink")
        self.assertRaises(ERROR, exchange.close, run)
        self.assertEqual((self.root / "hardlink").read_bytes(), BRIEF.encode())

    def test_interrupted_submission_or_release_recovers_actual_effect(self):
        # Stop a real subprocess without running Python cleanup handlers.
        wrapper = """
import os, runpy, sys
from pathlib import Path
leaf, when = sys.argv[1:3]
def interrupt(operation):
    def wrapped(source, target, **kwargs):
        match = os.path.basename(target) == leaf
        if match and when == 'before':
            os._exit(71)
        result = operation(source, target, **kwargs)
        if match and when == 'after':
            os._exit(71)
        return result
    return wrapped
os.replace = interrupt(os.replace)
Path.rename = interrupt(Path.rename)
sys.argv = sys.argv[3:]
runpy.run_path(sys.argv[0], run_name="__main__")
"""
        run = self.run_dir

        def stop(leaf, when, *args):
            child = subprocess.run([sys.executable, "-B", "-c", wrapper, leaf, when,
                                    SCRIPT, *args], input=BRIEF.encode(), capture_output=True,
                                   timeout=10)
            self.assertEqual(child.returncode, 71, child.stderr)

        a = self.cli("put", run, "proposals/A", body=b"preserved")
        for leaf in (".council", "B.md"):
            stop(leaf, "before", "put", run, "proposals/B")
            status = json.loads(self.cli("status", run))
            self.assertEqual(status[".proposals/A"], a)
            self.assertNotIn(".proposals/B", status)
        stop("B.md", "after", "put", run, "proposals/B")
        self.cli("put", run, "proposals/B", body=b"duplicate", ok=False)
        b = json.loads(self.cli("status", run))[".proposals/B"]
        c = self.cli("put", run, "proposals/C", body=b"third")
        stop("proposals", "before", "release", run, "proposals", a, b, c)
        self.assertFalse((run / "proposals").exists())
        stop("proposals", "after", "release", run, "proposals", a, b, c)
        self.assertEqual(json.loads(self.cli("status", run))["proposals/B"], b)
        self.assertEqual((run / "proposals/A.md").read_bytes(), b"preserved")
        self.cli("close", run)

    def test_write_failure_preserves_other_seats_and_refuses_unknown_changes(self):
        with exchange.locked(self.run_dir) as store:
            a = store.put("proposals/A", "preserved")
            replace = os.replace

            def fail(source, target, **kwargs):
                if Path(target).name == "B.md":
                    raise OSError("failed write")
                replace(source, target, **kwargs)

            with patch("os.replace", fail):
                self.assertRaises(OSError, store.put, "proposals/B", "unsent")
            self.assertEqual(store.receipts()[".proposals/A"], a)
            self.assertNotIn(".proposals/B", store.documents())
            store.put("proposals/B", BRIEF)
        exchange.close(self.run_dir)

    def test_cleanup_rechecks_remaining_documents_after_interruption(self):
        run = self.run_dir
        with exchange.locked(run) as store:
            self.publish(store, "proposals")
        unlink = Path.unlink

        def interrupt(path, **kwargs):
            unlink(path, **kwargs)
            if path.parent == run / "proposals":
                raise OSError("interrupted cleanup")

        with patch.object(Path, "unlink", interrupt):
            self.assertRaises(OSError, exchange.close, run)
        self.assertEqual(len(list((run / "proposals").iterdir())), 2)
        with exchange.locked(run) as store, self.assertRaises(exchange.CleanupInterrupted) as held:
            store.load_state()
        self.assertFalse(held.exception.runner_managed)
        self.cli("status", run, ok=False)
        extra = run / "preserve"
        extra.write_bytes(b"unrelated")
        self.assertRaises(ERROR, exchange.close, run)
        self.assertEqual(extra.read_bytes(), b"unrelated")
        extra.unlink()
        (run / "brief.md").write_bytes(b"changed")
        self.assertRaises(ValueError, exchange.close, run)
        (run / "brief.md").write_bytes(BRIEF.encode())
        exchange.close(run)
        self.assertFalse(run.exists())

    def test_only_an_authorized_runner_cleanup_can_be_resumed_by_the_runner(self):
        run = self.run_dir
        with exchange.locked(run) as store:
            store.save_state({"can_close": False})
        with self.assertRaises(ValueError) as denied:
            exchange.close(run)
        self.assertNotIsInstance(denied.exception, exchange.CleanupInterrupted)
        with exchange.locked(run) as store:
            store.save_state({"can_close": True})
        with patch.object(Path, "rmdir", side_effect=OSError("interrupted cleanup")):
            self.assertRaises(OSError, exchange.close, run)
        with exchange.locked(run) as store:
            for read in (store.load_state, store.documents, store.receipts):
                with self.assertRaises(exchange.CleanupInterrupted) as held:
                    read()
                self.assertTrue(held.exception.runner_managed)
            extra = run / "preserve"
            extra.write_bytes(b"unrelated")
            with self.assertRaises(ValueError) as invalid:
                store.load_state()
            self.assertNotIsInstance(invalid.exception, exchange.CleanupInterrupted)
        self.assertRaises(ValueError, exchange.close, run)
        self.assertEqual(extra.read_bytes(), b"unrelated")
        extra.unlink()
        exchange.close(run)
        self.assertFalse(run.exists())

    def test_changed_metadata_cannot_authorize_cleanup(self):
        run = self.run_dir
        with exchange.locked(run) as store:
            store.save_state({"can_close": False})
        marker = run / ".council"
        original = marker.read_bytes()
        record = json.loads(original)
        record["state"]["can_close"] = True
        marker.write_text(json.dumps(record), encoding="utf-8")
        self.assertRaises(ValueError, exchange.close, run)
        self.assertEqual((run / "brief.md").read_bytes(), BRIEF.encode())
        marker.write_bytes(original)
        self.assertRaises(ValueError, exchange.close, run)

    def test_store_operations_require_the_live_lock(self):
        with exchange.locked(self.run_dir) as store:
            self.assertEqual(store.documents(), {"brief": BRIEF})
        self.assertRaises(ValueError, store.put, "proposals/A", "stale")
        self.assertFalse((self.run_dir / ".proposals").exists())

    def test_private_storage_is_checked_before_writing_content(self):
        original = exchange._private

        def unavailable(path, directory=False):
            if directory:
                raise ValueError("unsupported permissions")
            return original(path, directory)

        with patch.object(exchange, "_private", unavailable), patch.object(
                exchange, "_write_new", wraps=exchange._write_new) as write:
            self.assertRaises(ValueError, exchange.create, BRIEF)
            self.assertNotIn(BRIEF.encode(), [call.args[1] for call in write.call_args_list])
        self.assertEqual(set(self.root.iterdir()), {self.repo, self.run_dir})

    def test_reusing_a_temporary_path_does_not_reuse_receipts(self):
        run = self.run_dir
        with exchange.locked(run) as store:
            old = store.put("proposals/A", BRIEF)
        exchange.close(run)

        def reuse(**options):
            run.mkdir(mode=0o700)
            return str(run)

        with patch.object(tempfile, "mkdtemp", reuse):
            self.assertEqual(exchange.create(BRIEF), run)
        with exchange.locked(run) as store:
            a, b, c = self.submit(store, "proposals")
            self.assertNotEqual(a, old)
            self.assertRaises(ValueError, store.release, "proposals", [old, b, c])

    def test_vote_check_is_read_only_while_an_update_needs_reconciliation(self):
        run = self.run_dir
        with exchange.locked(run) as store:
            facts, synth = self.prepare_vote(store)
            replace = os.replace

            def stop(source, target):
                if Path(target).name == "v2.md":
                    raise OSError("lost write")
                replace(source, target)

            with patch("os.replace", stop):
                self.assertRaises(OSError, store.put, "verified-facts/v2", "new evidence")
            before = (run / ".council").read_bytes()
            self.assertRaises(ValueError, store.check, facts, synth)
            self.assertEqual((run / ".council").read_bytes(), before)
            self.assertNotIn("verified-facts/v2", store.receipts())
            store.check(facts, synth)
