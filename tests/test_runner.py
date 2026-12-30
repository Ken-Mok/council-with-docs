"""Offline CLI integration, including separate processes for each chair action."""

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
import uuid

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "runner.py"
SESSION = {seat: str(uuid.UUID(int=ord(seat))) for seat in "ABC"}
PANEL = {
    "language": "繁體中文",
    "seats": {
        "A": {"name": "Private-A", "provider": "codex", "model": "alpha"},
        "B": {"name": "Private-B", "provider": "claude", "model": None},
        "C": {"name": "Private-C", "provider": "copilot", "model": "gamma"},
    },
}


class RunnerTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="runner tests ")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.env = dict(os.environ, PATH=str(self.root), TMPDIR=str(self.root))
        self.config = self.root / "panel.json"
        self.config.write_text(json.dumps(PANEL), encoding="utf-8")
        self.brief = self.root / "brief.md"
        self.brief.write_bytes("測試 $HOME `literal`\r\n".encode())

    def invoke(self, *args, body="", success=True, script=SCRIPT):
        result = subprocess.run(
            [sys.executable, "-B", script, *args], cwd=self.root, env=self.env,
            input=body.encode(), capture_output=True, timeout=15,
        )
        self.assertEqual(result.returncode == 0, success, (args, result.stdout, result.stderr))
        self.assertNotIn(b"Traceback", result.stderr)
        return result.stdout.decode() if success else result.stderr.decode()

    def start(self):
        path = self.invoke("init", "--config", self.config, "--brief", self.brief).strip()
        self.run_dir = Path(path)
        self.assertTrue(self.run_dir.is_absolute())
        return self.run_dir

    def status(self):
        return json.loads(self.invoke("status", self.run_dir))

    def compact(self, *args):
        output = self.invoke("--compact", *args)
        for private in (*SESSION.values(), "Private-A", "Private-B", "Private-C", "codex", "claude", "copilot",
                        "alpha", "beta", "gamma", "private diagnostic", "$literal", "$HOME"):
            self.assertNotIn(private, output)
        return json.loads(output)

    def providers(self):
        source = Path(__file__).with_name("fake_adviser.py").read_bytes()
        for name in ("claude", "copilot", "codex"):
            tool = self.root / name
            tool.write_bytes(f"#!{sys.executable}\n".encode() + source)
            tool.chmod(0o700)

    def calls(self, group, seat):
        log = self.root / (group.replace("/", "-") + "-" + seat)
        return [json.loads(line) for line in log.read_text().splitlines()]

    def step(self, success=True):
        return self.invoke("step", self.run_dir, "--dispatch", success=success)

    def release(self, group, success=True):
        return self.invoke("release", self.run_dir, group, success=success)

    def through_replies(self):
        self.providers()
        self.start()
        for group in ("proposals", "challenges", "replies"):
            if group == "replies":
                self.invoke("facts", self.run_dir, body="first facts")
            self.step()
            self.release(group)

    def synthesis(self, facts=1, base=0, success=True):
        previous = f"synthesis/v{base}" if base else "none"
        text = f"Facts: verified-facts/v{facts}\nBase: {previous}\nDecision {base + 1}"
        return self.invoke("synthesis", self.run_dir, body=text, success=success)

    def test_init_status_and_cleanup_without_providers(self):
        run = self.start()
        self.assertEqual((run / "brief.md").read_bytes(), self.brief.read_bytes())
        state = self.status()
        self.assertEqual(state["next"], "step RUN --dispatch")
        self.assertEqual(state["seats"]["A"]["name"], "Private-A")
        self.assertIsNone(state["seats"]["C"]["session"])
        self.assertEqual(state["usage"]["attempts"], 0)
        self.invoke("close", run, success=False)
        self.invoke("step", run, success=False)
        self.invoke("step", run, "--dis", success=False)
        self.invoke("step", run, "--dispatch", success=False)
        self.assertEqual(self.status(), state)
        self.invoke("abandon", run, "--confirm")
        self.invoke("close", run)
        self.assertFalse(run.exists())


    def test_compact_summary_omits_history_and_preserves_gates(self):
        self.providers()
        run = self.run_dir = Path(self.invoke("--compact", "init", "--config", self.config,
                                              "--brief", self.brief).strip())
        self.assertTrue(run.is_absolute())
        self.invoke("--comp", "status", run, success=False)
        self.invoke("status", run, "--compact", success=False)
        self.invoke("--compact", "step", run, "--dis", success=False)
        self.assertFalse(list(self.root.glob("proposals-*")))
        short = self.compact("step", run, "--dispatch")
        full = self.status()
        self.assertTrue(full["receipts"] and full["usage"] and full["seats"]["A"]["task"])
        expected = {k: full[k] for k in ("group", "next", "facts", "synthesis", "positions")}
        self.assertEqual(short, dict(expected, problems={}))
        self.assertEqual(self.compact("release", run, "proposals")["group"], "challenges")
        (self.root / "fail-B").touch()
        self.invoke("--compact", "step", run, "--dispatch", success=False)
        self.assertEqual(self.compact("status", run)["problems"],
                         {"B": {"status": "held", "error": "delivery unknown"}})
        self.invoke("--compact", "step", run, "--dispatch", success=False)
        self.invoke("--compact", "retry", run, "B", "--confirmed", success=False)
        queued = self.compact("retry", run, "B", "--confirmed-undelivered")
        self.assertEqual(queued["problems"], {"B": {"status": "queued", "error": None}})
        self.assertEqual(len(self.calls("challenges", "B")), 1)
        self.invoke("--compact", "close", run, success=False)
        self.assertEqual(self.compact("abandon", run, "--confirm")["group"], "abandoned")
        self.assertEqual(self.invoke("--compact", "close", run), "")
        self.assertFalse(run.exists())

    def test_preflight_every_seat_and_validate_panel_before_any_send(self):
        self.providers()
        valid_config = self.config.read_bytes()
        for entry in ({"provider": "codex"}, {"provider": "unknown", "model": None},
                      {"provider": "claude", "model": "--help"},
                      {"provider": [], "model": None}, {"provider": None, "model": None},
                      {"provider": {"codex": 1}, "model": None}):
            panel = json.loads(valid_config)
            panel["seats"]["C"] = entry
            self.config.write_text(json.dumps(panel))
            self.invoke("init", "--config", self.config, "--brief", self.brief, success=False)
            self.assertFalse(list(self.root.glob("council-*")))
        self.config.write_bytes(valid_config)
        (self.root / "copilot").unlink()
        self.start()
        self.step(success=False)
        self.assertFalse(list(self.root.glob("proposals-*")))

    def test_three_concurrent_clis_exact_released_inputs_resume_and_usage(self):
        self.providers()
        (self.root / "barrier").touch()
        run = self.start()
        result = self.step()
        self.assertNotIn("$literal", result)
        self.assertNotIn("$HOME", result)
        self.assertEqual(json.loads(result)["next"], "release RUN proposals")
        self.assertFalse((run / "proposals").exists())
        self.step(success=False)
        self.release("challenges", success=False)
        self.invoke("facts", run, body="early", success=False)
        for seat in "ABC":
            calls = self.calls("proposals", seat)
            self.assertEqual(len(calls), 1)
            text = calls[0]["prompt"]
            self.assertIn(self.brief.read_bytes().decode(), text)
            self.assertIn("繁體中文", text)
            self.assertIn("inversion", text)
            for private in ("Private-A", "Private-C", "Private-B", "codex", "claude", "copilot"):
                self.assertNotIn(private, text)
            self.assertEqual((run / f".proposals/{seat}.md").read_bytes(),
                             f"proposals by {seat} $literal\r\n".encode())
        self.release("proposals")
        self.step()
        for seat in "ABC":
            call = self.calls("challenges", seat)[0]
            self.assertIn(SESSION[seat], str(call["args"]))
            self.assertNotIn("$HOME", call["prompt"])
            for peer in "ABC":
                original = (run / f"proposals/{peer}.md").read_bytes().decode()
                self.assertEqual(original in call["prompt"], peer != seat)
        self.release("challenges")
        self.invoke("facts", run, body="observed 42")
        self.step()
        self.release("replies")
        self.synthesis()
        self.step()
        self.assertEqual(self.status()["positions"], {})
        self.release("votes/v1")
        state = self.status()
        self.assertEqual(state["positions"], {"A": "support", "B": "accept with reservations",
                                              "C": "object"})
        self.assertEqual(state["group"], "complete")
        self.assertEqual(self.compact("status", run), {
            "group": "complete", "next": "close RUN", "facts": "verified-facts/v1",
            "synthesis": "synthesis/v1", "positions": state["positions"], "problems": {},
        })
        self.assertEqual(state["usage"]["attempts"], 12)
        self.assertEqual(state["usage"]["totals"], {"input_tokens": 1200, "output_tokens": 240})
        self.assertEqual(state["usage"]["coverage"], {"input_tokens": 12, "output_tokens": 12})
        self.assertEqual(state["seats"]["A"]["session"], SESSION["A"])
        self.assertFalse(state["seats"]["A"]["model_verified"])
        self.assertTrue(state["seats"]["C"]["model_verified"])
        for seat in "ABC":
            self.assertIn("observed 42", self.calls("replies", seat)[0]["prompt"])
            vote = self.calls("votes/v1", seat)[0]
            self.assertNotIn("observed 42", vote["prompt"])
            self.assertIn("Decision 1", vote["prompt"])
            self.assertIn(SESSION[seat], str(vote["args"]))
        self.invoke("close", run)
        self.assertFalse(run.exists())

    def test_version_bound_votes_invalidation_and_two_revision_limit(self):
        self.through_replies()
        run = self.run_dir
        self.synthesis(facts=2, success=False)
        self.synthesis(base=1, success=False)
        self.synthesis()
        (self.root / "stale-A").touch()
        (self.root / "ambiguous-B").touch()
        self.step()
        self.release("votes/v1", success=False)
        self.assertEqual(self.status()["positions"], {})
        self.assertEqual(self.status()["seats"]["A"]["status"], "invalid")
        self.assertEqual(self.status()["seats"]["B"]["status"], "invalid")
        self.assertEqual(self.compact("status", run)["problems"],
                         {s: {"status": "invalid", "error": "invalid vote"} for s in "AB"})
        (self.root / "stale-A").unlink()
        (self.root / "ambiguous-B").unlink()
        self.invoke("facts", run, body="second findings")
        self.release("votes/v1", success=False)
        self.step(success=False)
        self.synthesis(facts=1, base=1, success=False)
        self.synthesis(facts=2, base=1)
        self.step()
        vote = self.calls("votes/v2", "B")[0]["prompt"]
        self.assertIn("second findings", vote)
        self.assertNotIn("Reason from A.", vote)
        self.assertNotIn("Decision 1", vote)
        self.release("votes/v2")
        self.assertEqual(self.status()["positions"]["C"], "object")
        self.invoke("facts", run, body="third findings")
        self.assertEqual(self.status()["positions"], {})
        self.synthesis(facts=3, base=2)
        self.step()
        self.release("votes/v3")
        self.assertEqual(self.status()["positions"]["B"], "accept with reservations")
        self.synthesis(facts=3, base=3, success=False)
        self.invoke("facts", run, body="further evidence")
        self.assertEqual(self.status()["group"], "limit")
        self.assertFalse(self.status()["positions"])
        self.step(success=False)
        self.invoke("close", run)

    def test_bom_only_chair_input_or_vote_body_is_rejected_without_mutation(self):
        mixed = " \ufeff\n\ufeff\t"
        self.brief.write_bytes(mixed.encode())
        self.invoke("init", "--config", self.config, "--brief", self.brief, success=False)
        self.assertFalse(list(self.root.glob("council-*")))
        original = "\ufeffEvidence\r\n"
        self.brief.write_bytes(original.encode())
        self.through_replies()
        run = self.run_dir
        self.assertEqual((run / "brief.md").read_bytes(), original.encode())
        self.invoke("facts", run, body=mixed, success=False)
        self.invoke("facts", run, body=original)
        self.assertEqual((run / "verified-facts/v2.md").read_bytes(), original.encode())
        self.invoke("synthesis", run, body="Facts: verified-facts/v2\nBase: none\n" + mixed,
                    success=False)
        self.synthesis(facts=2)
        (self.root / "empty-reason-A").touch()
        self.step()
        self.release("votes/v1", success=False)
        self.assertEqual(self.status()["seats"]["A"]["status"], "invalid")

    def test_bom_only_output_holds_one_seat_and_preserves_other_drafts(self):
        self.providers()
        run = self.start()
        (self.root / "bom-A").touch()
        self.step(success=False)
        state = self.status()
        self.assertEqual(state["seats"]["A"]["status"], "held")
        self.invoke("recover", run, "A", "--session", SESSION["C"], body="wrong", success=False)
        self.invoke("retry", run, "A", "--confirmed-undelivered", success=False)
        self.step(success=False)
        self.assertFalse(list(self.root.glob("challenges-*")))
        self.assertEqual(state["seats"]["A"]["session"], SESSION["A"])
        self.assertEqual(state["usage"]["reported"], 3)
        self.assertEqual(self.compact("status", run)["problems"],
                         {"A": {"status": "held", "error": "invalid reply, verify original"}})
        self.assertNotIn(".proposals/A", state["receipts"])
        for seat in "BC":
            self.assertEqual(state["seats"][seat]["status"], "recorded")
            self.assertEqual((run / f".proposals/{seat}.md").read_bytes(),
                             f"proposals by {seat} $literal\r\n".encode())
        self.invoke("recover", run, success=False)
        self.release("proposals", success=False)
        for invalid in ("\ufeff\ufeff\n", "\n\ufeff \ufeff", "text\x00"):
            self.invoke("recover", run, "A", "--session", SESSION["A"], body=invalid, success=False)
        self.assertEqual(self.status(), state)
        original = "\ufeffVerified original\r\n"
        self.invoke("recover", run, "A", "--session", SESSION["A"], body=original)
        self.assertEqual((run / ".proposals/A.md").read_bytes(), original.encode())
        self.release("proposals")
        self.assertEqual(len(self.calls("proposals", "A")), 1)
        (self.root / "bom-A").unlink()
        self.step()
        call = self.calls("challenges", "A")[0]
        self.assertIn(SESSION["A"], call["args"])
        self.assertNotIn(SESSION["C"], call["args"])
        self.assertIn("proposals by B", call["prompt"])

    def test_invalid_reply_keeps_reported_identity_and_usage_on_resume(self):
        self.providers()
        run = self.start()
        self.step()
        self.release("proposals")
        (self.root / "bom-C").touch()
        self.step(success=False)
        self.invoke("retry", run, "C", "--confirmed-undelivered", success=False)
        self.invoke("recover", run, "C", "--session", SESSION["A"], body="wrong", success=False)
        seat = self.status()["seats"]["C"]
        self.assertEqual(seat["status"], "held")
        self.assertEqual(seat["session"], SESSION["C"])
        self.assertEqual(seat["reported_model"], "gamma")
        self.assertTrue(seat["model_verified"])
        self.assertEqual(seat["usage"]["totals"], {"input_tokens": 200, "output_tokens": 40})
        self.invoke("recover", run, "C", "--session", SESSION["C"], body="verified challenge")
        self.release("challenges")
        recovered = self.status()["seats"]["C"]
        self.assertEqual(recovered["usage"], seat["usage"])
        self.assertEqual(recovered["reported_model"], "gamma")
        self.assertEqual(len(self.calls("challenges", "C")), 1)

    def test_invalid_reply_with_wrong_model_cannot_be_retried_or_recovered(self):
        self.providers()
        for group in ("proposals", "challenges"):
            with self.subTest(group=group):
                run = self.start()
                if group == "challenges":
                    self.step()
                    self.release("proposals")
                for marker in ("model-mismatch", "bom-C"):
                    (self.root / marker).touch()
                self.step(success=False)
                for marker in ("model-mismatch", "bom-C"):
                    (self.root / marker).unlink()
                self.invoke("retry", run, "C", "--confirmed-undelivered", success=False)
                self.invoke("recover", run, "C", "--session", SESSION["C"], body="wrong", success=False)
                self.release(group, success=False)
                self.step(success=False)
                seat = self.status()["seats"]["C"]
                self.assertEqual(seat["status"], "blocked")
                self.assertEqual(seat["session"], SESSION["C"])
                self.assertEqual(seat["reported_model"], "different")
                self.assertEqual(seat["usage"]["unknown"], 0)
                self.assertEqual(len(self.calls(group, "C")), 1)

    def test_failure_can_recover_only_original_session_without_replay(self):
        self.providers()
        run = self.start()
        self.step()
        self.release("proposals")
        (self.root / "fail-B").touch()
        self.step(success=False)
        state = self.status()
        self.assertEqual(state["seats"]["B"]["status"], "held")
        self.assertEqual(self.compact("status", run)["problems"],
                         {"B": {"status": "held", "error": "delivery unknown"}})
        self.assertEqual(state["usage"]["unknown"], 1)
        self.assertNotIn("private diagnostic", str(state))
        self.step(success=False)
        self.release("challenges", success=False)
        self.invoke("recover", run, "B", "--session", SESSION["A"], body="wrong", success=False)
        self.invoke("recover", run, "B", "--session", SESSION["B"], body="original\r\n")
        self.assertEqual((run / ".challenges/B.md").read_bytes(), b"original\r\n")
        self.assertEqual(self.status()["usage"]["unknown"], 1)
        self.release("challenges")
        for seat in "ABC":
            self.assertEqual(len(self.calls("challenges", seat)), 1)

    def test_retry_requires_explicit_non_delivery_and_is_limited_to_one_seat_once(self):
        self.providers()
        run = self.start()
        (self.root / "fail-B").touch()
        self.step(success=False)
        self.invoke("retry", run, "B", success=False)
        self.invoke("retry", run, "B", "--confirmed-undelivered")
        self.assertEqual(len(self.calls("proposals", "B")), 1)
        self.step(success=False)
        self.invoke("retry", run, "B", "--confirmed-undelivered", success=False)
        self.assertEqual(len(self.calls("proposals", "B")), 2)
        self.assertEqual(self.calls("proposals", "B")[0], self.calls("proposals", "B")[1])
        for seat in "AC":
            self.assertEqual(len(self.calls("proposals", seat)), 1)
        self.invoke("close", run, success=False)
        self.invoke("abandon", run, "--confirm")
        self.invoke("close", run)

    def test_a_recovered_codex_baseline_remains_unknown_on_resume(self):
        self.providers()
        run = self.start()
        (self.root / "fail-A").touch()
        self.step(success=False)
        self.invoke("recover", run, "A", "--session", SESSION["A"], body="verified original")
        self.release("proposals")
        (self.root / "fail-A").unlink()
        self.step()
        report = self.status()["seats"]["A"]["usage"]
        self.assertEqual(report["unknown"], 2)
        self.assertEqual(report["totals"], {})

    def test_duplicate_session_for_same_provider_blocks_the_group(self):
        self.providers()
        seats = {s: {"provider": "codex", "model": None} for s in "ABC"}
        self.config.write_text(json.dumps({"seats": seats}))
        self.start()
        for seat in "BC":
            (self.root / f"wrong-session-{seat}").touch()
        self.step(success=False)
        state = self.status()
        self.assertEqual(state["seats"]["A"]["name"], "A")
        self.assertEqual(state["language"], "English")
        self.assertEqual(sum(s["status"] == "blocked" for s in state["seats"].values()), 1)
        self.release("proposals", success=False)

    def test_invalid_reply_cannot_hide_a_duplicate_provider_session(self):
        self.providers()
        self.config.write_text(json.dumps({"seats": {
            s: {"provider": "codex", "model": None} for s in "ABC"}}))
        run = self.start()
        for marker in ("bom-B", "wrong-session-B", "wrong-session-C"):
            (self.root / marker).touch()
        self.step(success=False)
        self.assertEqual(self.status()["seats"]["B"]["status"], "blocked")
        self.invoke("retry", run, "B", "--confirmed-undelivered", success=False)
        self.invoke("recover", run, "B", "--session", str(uuid.UUID(int=99)),
                    body="conflicting", success=False)
        self.release("proposals", success=False)
        self.assertTrue((run / ".proposals/A.md").is_file())

    def test_queued_retry_and_invalid_vote_do_not_deadlock_each_other(self):
        self.through_replies()
        self.invoke("facts", self.run_dir, body="new base evidence")
        self.synthesis(facts=2)
        (self.root / "stale-A").touch()
        (self.root / "fail-B").touch()
        self.step(success=False)
        self.invoke("retry", self.run_dir, "B", "--confirmed-undelivered")
        (self.root / "fail-B").unlink()
        self.assertEqual(self.status()["next"], "synthesis RUN < synthesis.md")
        self.step(success=False)
        self.release("votes/v1", success=False)
        self.invoke("facts", self.run_dir, body="replacement evidence")
        self.synthesis(facts=3, base=1)
        self.assertEqual(self.status()["group"], "votes/v2")
        (self.root / "stale-A").unlink()
        self.step()
        self.release("votes/v2")
        self.assertEqual(len(self.calls("votes/v1", "B")), 1)
        for seat in "ABC":
            prompt = self.calls("votes/v2", seat)[0]["prompt"]
            self.assertEqual("Decision 1" in prompt, seat == "B")
            self.assertEqual("new base evidence" in prompt, seat == "B")
            self.assertIn("Decision 2", prompt)
            self.assertIn("replacement evidence", prompt)

    def test_wrong_session_blocks_release_and_retry(self):
        self.providers()
        run = self.start()
        self.step()
        self.release("proposals")
        (self.root / "wrong-session-A").touch()
        self.step(success=False)
        state = self.status()
        self.assertEqual(state["seats"]["A"]["status"], "blocked")
        self.assertEqual(state["seats"]["A"]["session"], SESSION["A"])
        self.invoke("retry", run, "A", "--confirmed-undelivered", success=False)
        self.invoke("recover", run, "A", "--session", SESSION["A"], body="unverified", success=False)
        self.release("challenges", success=False)

    def test_copilot_usage_without_model_cannot_hide_a_wrong_vote_model(self):
        (self.root / "usage-without-model").touch()
        self.through_replies()
        run = self.run_dir
        seat = self.status()["seats"]["C"]
        self.assertIsNone(seat["reported_model"])
        self.assertFalse(seat["model_verified"])
        self.synthesis()
        (self.root / "model-mismatch").touch()
        self.step(success=False)
        self.assertEqual(self.status()["seats"]["C"]["status"], "blocked")
        self.release("votes/v1", success=False)
        self.invoke("retry", run, "C", "--confirmed-undelivered", success=False)
        replacement = "Synthesis: synthesis/v1\nFacts: verified-facts/v1\nPosition: support\nReason."
        self.invoke("recover", run, "C", "--session", SESSION["C"], body=replacement, success=False)
        self.assertFalse((run / ".votes/v1/C.md").exists())
        self.assertFalse(self.status()["positions"])

    def test_wrong_model_blocks_release_and_retry(self):
        self.providers()
        run = self.start()
        (self.root / "model-mismatch").touch()
        self.step(success=False)
        state = self.status()
        self.assertEqual(state["seats"]["C"]["status"], "blocked")
        self.assertEqual(state["seats"]["C"]["reported_model"], "different")
        self.assertEqual(self.compact("status", run)["problems"],
                         {"C": {"status": "blocked", "error": "provider mismatch"}})
        self.invoke("retry", run, "C", "--confirmed-undelivered", success=False)
        self.invoke("recover", run, "C", "--session", SESSION["C"], body="unverified", success=False)
        self.release("proposals", success=False)
        self.step(success=False)

    def interrupt(self, hook, *args, script=SCRIPT):
        wrapper = "import os, runpy, sys\n" + hook + """
sys.argv = sys.argv[1:]
sys.path.insert(0, os.path.dirname(sys.argv[0]))
runpy.run_path(sys.argv[0], run_name="__main__")
"""
        process = subprocess.run([sys.executable, "-B", "-c", wrapper, script, *args],
                                 cwd=self.root, env=self.env, capture_output=True, timeout=10)
        self.assertEqual(process.returncode, 71, process.stderr)

    def test_interrupted_cleanup_resumes_only_when_safe(self):
        hook = """
from pathlib import Path
unlink = Path.unlink
def stop(path, *args, **kwargs):
    unlink(path, *args, **kwargs)
    if path.name == 'brief.md':
        os._exit(71)
Path.unlink = stop
"""
        run = self.start()
        self.invoke("abandon", run, "--confirm")
        self.interrupt(hook, "close", run)
        self.assertFalse((run / "brief.md").exists())
        self.invoke("status", run, success=False)
        unknown = run / "personal"
        unknown.write_bytes(b"preserve")
        self.invoke("close", run, success=False)
        self.assertEqual(unknown.read_bytes(), b"preserve")
        unknown.unlink()
        self.invoke("close", run)
        self.assertFalse(run.exists())

        exchange = SCRIPT.with_name("exchange.py")
        manual = Path(self.invoke("init", body="manual", script=exchange).strip())
        self.interrupt(hook, "close", manual, script=exchange)
        self.invoke("close", manual, success=False)
        self.assertTrue(manual.exists())
        self.invoke("close", manual, script=exchange)

    def test_invalid_saved_output_cannot_trap_valid_peers_during_recovery(self):
        # Persist a journal containing one invalid result before any document is written.
        hook = """
sys.path.insert(0, os.path.dirname(sys.argv[1]))
import exchange
save = exchange._Store.save_state
def stop(store, state):
    calls = state["calls"]
    if calls and all(c["status"] == "saved" for c in calls):
        calls[0]["text"] = chr(0xfeff)
        save(store, state)
        os._exit(71)
    save(store, state)
exchange._Store.save_state = stop
"""
        self.providers()
        run = self.start()
        self.interrupt(hook, "step", run, "--dispatch")
        self.invoke("recover", run)
        state = self.status()
        self.assertEqual(state["seats"]["A"]["status"], "held")
        self.assertEqual(state["seats"]["A"]["session"], SESSION["A"])
        self.assertEqual(set(state["receipts"]), {"brief", ".proposals/B", ".proposals/C"})
        self.invoke("retry", run, "A", "--confirmed-undelivered", success=False)
        self.invoke("recover", run, "A", "--session", SESSION["C"], body="wrong", success=False)
        self.invoke("recover", run, "A", "--session", SESSION["A"], body="original")
        self.release("proposals")
        self.assertEqual(state["usage"], self.status()["usage"])

    def test_crash_after_local_write_reconciles_original_result_without_resending(self):
        hook = """
replace = os.replace
def stop(source, target):
    replace(source, target)
    if os.path.basename(target) == 'A.md':
        os._exit(71)
os.replace = stop
"""
        self.providers()
        run = self.start()
        self.interrupt(hook, "step", run, "--dispatch")
        self.assertEqual(self.status()["next"], "recover RUN")
        self.assertEqual(self.compact("status", run)["problems"],
                         {s: {"status": "saved", "error": None} for s in "ABC"})
        self.step(success=False)
        self.assertTrue((run / ".proposals/A.md").exists())
        self.invoke("recover", run)
        self.release("proposals")
        for seat in "ABC":
            self.assertEqual(len(self.calls("proposals", seat)), 1)
            self.assertEqual((run / f"proposals/{seat}.md").read_bytes(),
                             f"proposals by {seat} $literal\r\n".encode())

    @unittest.skipUnless(os.name == "posix", "POSIX signals")
    def test_termination_during_dispatch_keeps_uncertain_deliveries_held(self):
        self.providers()
        run = self.start()
        (self.root / "pause").touch()
        with subprocess.Popen([sys.executable, SCRIPT, "step", run, "--dispatch"], cwd=self.root,
                              env=self.env, stdout=subprocess.PIPE, stderr=subprocess.PIPE) as child:
            try:
                for _ in range(300):
                    if len(list(self.root.glob("proposals-*"))) == 3:
                        break
                    time.sleep(0.01)
                child.terminate()
                child.communicate(timeout=5)
                self.assertNotEqual(child.returncode, 0)
            finally:
                if child.poll() is None:
                    child.kill()
        (self.root / "pause").unlink()
        state = self.status()
        self.assertEqual(state["usage"]["unknown"], 3)
        self.step(success=False)
        for seat in "ABC":
            self.assertEqual(state["seats"][seat]["status"], "held")
            self.assertEqual(len(self.calls("proposals", seat)), 1)


if __name__ == "__main__":
    unittest.main()
