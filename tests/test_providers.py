"""Exercise native CLI contracts without any provider, account or network."""

import fcntl
import json
import os
from pathlib import Path
import sys
import tempfile
from threading import Event, Timer
import time
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import providers


SESSION = "dcbf7014-817c-4693-b332-31367bd78415"
OTHER = "5ce9a9fb-59c0-4dae-833a-e35679d7a023"
PROMPT = "Private input\n標題 `echo this` $HOME --flag\n"
ANSWER = "第一行\r\n\nSecond line.\n"

# These are reduced fixtures, including intermediate events that must never
# become the answer or be counted a second time.
CLAUDE = {
    "type": "result", "subtype": "success", "is_error": False, "stop_reason": "end_turn",
    "session_id": SESSION, "result": ANSWER,
    "usage": {"input_tokens": 5, "cache_read_input_tokens": 23,
              "cache_creation_input_tokens": 8, "output_tokens": 7},
    "modelUsage": {"claude-sonnet-4-6": {"inputTokens": 456, "outputTokens": 123}},
}
COPILOT = [
    {"type": "session.start", "data": {"sessionId": SESSION}},
    {"type": "assistant.message_delta", "data": {"deltaContent": "partial"}},
    {"type": "assistant.message", "data": {"phase": "commentary", "content": "progress"}},
    {"type": "assistant.usage", "id": "a", "data": {
        "model": "gamma", "inputTokens": 40, "cacheReadTokens": 12, "outputTokens": 5}},
    {"type": "assistant.message", "data": {"content": ANSWER, "outputTokens": 3}},
    {"type": "assistant.message", "agentId": "nested", "data": {"content": "subagent"}},
    {"type": "assistant.usage", "id": "b", "data": {
        "model": "gamma", "inputTokens": 11, "outputTokens": 3}},
    {"type": "session.shutdown", "data": {"shutdownType": "routine", "modelMetrics": {
        "gamma": {"usage": {"inputTokens": 999}}}}},
    {"type": "result", "exitCode": 0, "sessionId": SESSION, "usage": {"premiumRequests": 1}},
]
CODEX = [
    {"type": "thread.started", "thread_id": SESSION},
    {"type": "turn.started"},
    {"type": "item.completed", "item": {"type": "agent_message", "phase": "commentary",
                                        "text": "progress"}},
    {"type": "item.completed", "item": {"type": "agent_message", "text": ANSWER,
                                        "phase": "final_answer"}},
    {"type": "turn.completed", "usage": {"input_tokens": 50, "cached_input_tokens": 32,
                                         "output_tokens": 16, "reasoning_output_tokens": 2}},
]


def output(*events):
    return b"\n".join(json.dumps(e, ensure_ascii=False).encode() for e in events)


FAKE = """
import fcntl, json, os, pathlib, sys, time
root = pathlib.Path(__file__).parent
payload = sys.stdin.buffer.read()
(root / 'record').write_text(json.dumps([
    sys.argv[1:], payload.decode(), os.getcwd(), os.environ.get("COPILOT_ALLOW_ALL")
]))
print("private diagnostics", file=sys.stderr)
mode = os.getenv("REPORT")
if mode and "--usage-output-file" in sys.argv:
    report = pathlib.Path(sys.argv[sys.argv.index("--usage-output-file") + 1])
    if mode == "file":
        report.write_bytes((root / "metrics").read_bytes())
    elif mode == "link":
        report.symlink_to(root / "metrics")
    elif mode == "fifo":
        os.mkfifo(report)
    elif mode == "large":
        report.write_bytes(b" " * (5 * 1024 * 1024))
if os.getenv('BLOCK'):
    if os.fork() == 0:
        with (root / 'lock').open('w') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            time.sleep(30)
    sys.exit(0)
sys.stdout.buffer.write((root / 'response').read_bytes())
sys.exit(int(os.getenv('STATUS', 0)))
"""


class ProviderTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="provider test ")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.record = self.root / "record"
        env = patch.dict(os.environ, {
            "PATH": str(self.root), "TMPDIR": str(self.root), "COPILOT_ALLOW_ALL": "true",
        }, clear=True)
        env.start()
        self.addCleanup(env.stop)
        for provider in ("claude", "copilot", "codex"):
            exe = self.root / provider
            exe.write_text(f"#!{sys.executable}\n{FAKE}")
            exe.chmod(0o700)

    def call(self, provider, data, **kwargs):
        (self.root / "response").write_bytes(data)
        return providers.invoke(provider, PROMPT, **kwargs)

    def record_for(self, *flags):
        args, prompt, cwd, allow = json.loads(self.record.read_text())
        self.assertEqual(prompt, PROMPT)
        self.assertNotIn("Private input", str(args))
        self.assertFalse(Path(cwd).is_relative_to(self.root))
        self.assertFalse(Path(cwd).exists())
        for flag in flags:
            self.assertIn(flag, args)
        for arg in args:
            self.assertFalse(arg.startswith(("--allow-all", "--dangerously", "--yolo")))
        return args, cwd, allow

    def test_claude_usage_is_per_turn_and_tools_are_disabled(self):
        result = self.call("claude", output(CLAUDE), session=SESSION, model="sonnet")
        self.assertEqual(result, providers.Result(ANSWER, SESSION, {
            "input_tokens": 5, "cached_input_tokens": 23,
            "cache_creation_input_tokens": 8, "output_tokens": 7}, "claude-sonnet-4-6"))
        args, _, _ = self.record_for("-p", "--output-format", "json", "--strict-mcp-config",
                                      "--safe-mode", "--disallowedTools", "mcp__*")
        self.assertEqual(args[args.index("--resume") + 1], SESSION)
        self.assertEqual(args[args.index("--model") + 1], "sonnet")
        self.assertEqual(args[args.index("--tools") + 1], "")
        self.assertNotIn("--bare", args)

    def test_copilot_uses_completed_main_message_and_per_call_usage(self):
        result = self.call("copilot", output(*COPILOT), model="gamma")
        self.assertEqual(result, providers.Result(ANSWER, SESSION, {
            "input_tokens": 51, "output_tokens": 8}, "gamma"))
        args, cwd, allow = self.record_for("--output-format", "json", "--disable-builtin-mcps",
                                            "--sync-session=off", "--no-auto-update")
        self.assertIsNone(allow)
        self.assertEqual(args[args.index("--available-tools") + 1], "")
        self.assertEqual(args[args.index("-C") + 1], cwd)
        self.assertNotIn("--resume", str(args))
        # History aggregates alone cannot identify the turn, but the message
        # itself reports output tokens.
        resumed = self.call("copilot", output(COPILOT[4], *COPILOT[-2:]), session=SESSION)
        self.assertEqual(resumed.usage, {"output_tokens": 3})
        self.record_for("--resume=" + SESSION)

    def test_missing_copilot_names_never_erase_a_reported_model(self):
        message = {"type": "assistant.message", "data": {"content": ANSWER, "model": "other"}}
        final = {"type": "model.call_final_result", "data": {"model": "other", "result": "success"}}
        aggregate = {"type": "session.shutdown", "data": {"shutdownType": "routine",
                     "modelMetrics": {"other": {"usage": {"inputTokens": 27}}}}}
        for evidence in ([message], [COPILOT[4], final], [COPILOT[4], aggregate]):
            for unknown in ({}, {"model": None}, {"model": ""}):
                with self.subTest(source=evidence[-1]["type"], missing=unknown):
                    usage = {"type": "assistant.usage", "data": {"inputTokens": 17, **unknown}}
                    data = output(*evidence, usage, COPILOT[-1])
                    result = self.call("copilot", data, model="expected", session=SESSION)
                    self.assertEqual(result.model, "other")
                    self.assertEqual(result.usage["input_tokens"], 17)

    def test_copilot_conflicting_or_invalid_model_reports_block_the_session(self):
        message = {"type": "assistant.message", "data": {"content": ANSWER, "model": "expected"}}
        for kind, model in (("model.call_final_result", "other"), ("assistant.usage", "other"),
                            ("assistant.message", "other"), ("assistant.usage", "private value"),
                            ("assistant.usage", False), ("model.call_final_result", ["model"])):
            event = {"type": kind, "data": {"model": model, "content": ANSWER, "result": "success"}}
            with self.subTest(kind=kind, model=model):
                with self.assertRaises(providers.SessionMismatch) as failure:
                    self.call("copilot", output(message, event, COPILOT[-1]))
                self.assertNotIn("private value", str(failure.exception))

        (self.root / "metrics").write_bytes(output({"modelMetrics": {
            "other": {"usage": {"inputTokens": 40, "outputTokens": 13}}}}))
        for evidence in ([message], [COPILOT[4], COPILOT[-2]]):
            with self.subTest(source=evidence[-1]["type"]), patch.dict(os.environ, REPORT="file"):
                with self.assertRaises(providers.SessionMismatch):
                    self.call("copilot", output(*evidence, COPILOT[-1]))

    def test_copilot_current_model_is_independent_of_nested_and_historical_calls(self):
        message = {"type": "assistant.message", "data": {"content": ANSWER, "model": "actual"}}
        nested = {"type": "assistant.usage", "agentId": "nested",
                  "data": {"model": "helper", "outputTokens": 2}}
        history = {"type": "session.shutdown", "data": {"shutdownType": "routine",
                   "modelMetrics": {"actual": {}, "other": {}}}}
        resumed = {"type": "session.resume", "data": {"selectedModel": "default"}}
        result = self.call("copilot", output(resumed, nested, message, history, COPILOT[-1]),
                           session=SESSION)
        self.assertEqual(result.model, "actual")
        checkpoint = {"type": "session.usage_checkpoint", "data": {
            "accountingSnapshot": {"modelMetrics": {"prior-turn": {}}}}}
        result = self.call("copilot", output(resumed, checkpoint, message, COPILOT[-1]),
                           session=SESSION)
        self.assertEqual(result.model, "actual")
        # Totals alone can cover earlier turns or auxiliary calls.
        unknown = self.call("copilot", output(resumed, COPILOT[4], history, COPILOT[-1]),
                            session=SESSION)
        self.assertIsNone(unknown.model)
        totals = dict(CLAUDE, modelUsage={"actual": {}, "other": {}})
        self.assertIsNone(self.call("claude", output(totals), session=SESSION).model)
        with self.assertRaises(providers.SessionMismatch):
            self.call("claude", output(dict(CLAUDE, modelUsage={"actual": {}, "bad name": {}})))

    def test_reject_bom_only_markdown_before_handoff_on_every_cli(self):
        empty = "\ufeff\r\n"
        for provider, data in (
            ("claude", output(dict(CLAUDE, result=empty))),
            ("copilot", output({"type": "assistant.message", "data": {"content": empty}},
                               COPILOT[-1])),
            ("codex", output(*CODEX[:2], {"type": "item.completed", "item": {
                "type": "agent_message", "text": empty}}, CODEX[-1])),
        ):
            with self.subTest(provider=provider):
                with self.assertRaises(providers.ProviderError) as failure:
                    self.call(provider, data)
                self.assertEqual(getattr(failure.exception, "session", None), SESSION)
                self.assertIsInstance(failure.exception, providers.InvalidReply)
        text = empty + ANSWER
        self.assertEqual(self.call("claude", output(dict(CLAUDE, result=text))).text, text)

    def test_completed_invalid_reply_carries_only_verified_metadata(self):
        claude = dict(CLAUDE, usage={"input_tokens": 12}, result="private reply\ud800")
        message = {"type": "assistant.message", "data": {"model": "gamma", "content": ""}}
        snapshot = {"modelMetrics": {"gamma": {"usage": {"inputTokens": 31}}}}
        checkpoint = {"type": "session.usage_checkpoint", "data": {"accountingSnapshot": snapshot}}
        for provider, data, model, usage in (
            ("claude", json.dumps(claude).encode(), "claude-sonnet-4-6", {"input_tokens": 12}),
            ("claude", output(dict(claude, result={"bad": "private reply"})),
             "claude-sonnet-4-6", {"input_tokens": 12}),
            ("copilot", output(message, checkpoint, COPILOT[-1]), "gamma", {"input_tokens": 31}),
            ("copilot", output(COPILOT[3], COPILOT[-1]), "gamma",
             {"input_tokens": 40, "cached_input_tokens": 12, "output_tokens": 5}),
            ("codex", output(*CODEX[:2], CODEX[-1]), None, CODEX[-1]["usage"]),
        ):
            with self.subTest(provider=provider, usage=usage):
                with self.assertRaises(providers.ProviderError) as failure:
                    self.call(provider, data)
                error = failure.exception
                self.assertEqual(vars(error), {"session": SESSION, "model": model, "usage": usage})
                self.assertIsInstance(error, providers.InvalidReply)
                self.assertNotIn("private reply", repr(error.args))
                self.assertNotIn("private reply", str(error))
                self.assertIsNone(error.__context__)

    def test_identity_conflicts_precede_invalid_reply_handling(self):
        with self.assertRaises(providers.SessionMismatch):
            self.call("claude", output(dict(CLAUDE, result="")), session=OTHER)
        message = {"type": "assistant.message", "data": {"model": "other", "content": ""}}
        with self.assertRaises(providers.SessionMismatch):
            self.call("copilot", output(message, COPILOT[3], COPILOT[-1]))
        # Incomplete transport output is still uncertain, with no asserted receipt.
        with self.assertRaises(providers.ProviderError) as failure:
            self.call("codex", output(*CODEX[:-1]))
        self.assertFalse(hasattr(failure.exception, "session"))

    def test_copilot_checkpoint_for_another_model_does_not_count(self):
        totals = {"inputTokens": 7777, "outputTokens": 8888}
        snapshot = {"modelMetrics": {"different": {"usage": totals}}}
        checkpoint = {"type": "session.usage_checkpoint", "data": {"accountingSnapshot": snapshot}}
        message = {"type": "assistant.message", "data": {"model": "gamma", "content": ANSWER}}
        result = self.call("copilot", output(message, checkpoint, COPILOT[-1]), model="gamma")
        self.assertEqual(result, providers.Result(ANSWER, SESSION, {}, "gamma"))
        # Identity can arrive after a checkpoint. Keep a reliable message count.
        final = {"type": "model.call_final_result", "data": {"model": "gamma", "result": "success"}}
        result = self.call("copilot", output(COPILOT[4], checkpoint, final, COPILOT[-1]))
        self.assertEqual(result, providers.Result(ANSWER, SESSION, {"output_tokens": 3}, "gamma"))
        # A progress message does not make a checkpoint final.
        snapshot["modelMetrics"] = {"gamma": {"usage": totals}}
        result = self.call("copilot", output(COPILOT[2], checkpoint, message, COPILOT[-1]))
        self.assertEqual(result.usage, {})

    def test_copilot_resumed_cache_marker_is_metadata(self):
        marker = {"type": "prompt_cache_prefix_change", "data": {}}
        result = self.call("copilot", output(marker, COPILOT[4], COPILOT[-1]), session=SESSION)
        self.assertEqual(result.text, ANSWER)
        self.assertEqual(result.usage, {"output_tokens": 3})
        with self.assertRaises(providers.ProviderError):
            self.call("copilot", output(dict(marker, type="unknown"), *COPILOT))

    def test_copilot_usage_file_from_fresh_and_resumed_cli(self):
        # Copilot 1.0.129 can omit assistant.usage from JSONL. The private
        # report duplicates per-model totals inside agentMetrics.
        records = [
            {"type": "model.call_finished", "data": {"outcome": "success"}},
            {"type": "assistant.message", "data": {
                "content": ANSWER, "model": "gpt-4.1", "outputTokens": 13}},
            {"type": "model.call_final_result", "data": {
                "model": "gpt-4.1", "result": "success", "isByok": True}},
            {"type": "session.usage_checkpoint", "data": {"totalNanoAiu": 0}},
            COPILOT[-1],
        ]
        partial = self.call("copilot", output(*records))
        self.assertEqual(partial.usage, {"output_tokens": 13})
        self.assertEqual(partial.model, "gpt-4.1")
        previous = None
        for n in (1, 2):
            counts = {"inputTokens": 43*n, "outputTokens": 13*n, "cacheReadTokens": 7*n,
                      "cacheWriteTokens": 0, "reasoningTokens": 2*n}
            metrics = {"gpt-4.1": {"usage": counts}}
            (self.root / "metrics").write_bytes(output({
                "modelMetrics": metrics, "agentMetrics": {"main": {"modelMetrics": metrics}}}))
            with patch.dict(os.environ, REPORT="file"):
                result = self.call("copilot", output(*records), previous_usage=previous,
                                   session=SESSION if n == 2 else None)
            args, cwd, _ = self.record_for("--usage-output-file")
            report = Path(args[args.index("--usage-output-file") + 1])
            self.assertEqual(report.parent, Path(cwd))
            self.assertFalse(report.exists())
            self.assertEqual(result.usage, {
                "input_tokens": 43, "output_tokens": 13, "cached_input_tokens": 7,
                "cache_creation_input_tokens": 0, "reasoning_output_tokens": 2,
            })
            previous = result.usage
        (self.root / "metrics").write_bytes(output({"modelMetrics": {"gamma": {"usage": counts}}}))
        with patch.dict(os.environ, REPORT="file"):
            result = self.call("copilot", output(*COPILOT))
            self.assertEqual(result.usage, {"input_tokens": 51, "output_tokens": 8})

    def test_copilot_usage_file_must_be_small_private_regular_file(self):
        (self.root / "metrics").write_text('{"modelMetrics": {}}')
        for mode in ("link", "fifo", "large"):
            with self.subTest(mode=mode), patch.dict(os.environ, REPORT=mode):
                with self.assertRaises(providers.ProviderError):
                    self.call("copilot", output(*COPILOT))

    def test_copilot_aggregate_fallback_uses_last_snapshot_once(self):
        counts = {"inputTokens": 17, "outputTokens": 13, "cacheReadTokens": 2}
        metrics = {"modelMetrics": {"gamma": {"usage": counts}}}
        checkpoint = {"type": "session.usage_checkpoint", "data": {"accountingSnapshot": metrics}}
        shutdown = {"type": "session.shutdown", "data": {**metrics, "shutdownType": "routine"}}
        for trailing in ([], [shutdown]):
            data = output(COPILOT[4], checkpoint, checkpoint, *trailing, COPILOT[-1])
            fresh = self.call("copilot", data)
            self.assertEqual(fresh.model, "gamma")
            self.assertEqual(fresh.usage, {
                "input_tokens": 17, "output_tokens": 13, "cached_input_tokens": 2})
            resumed = self.call("copilot", data, session=SESSION, previous_usage={
                "input_tokens": 8, "output_tokens": 3})
            self.assertEqual(resumed.usage, {"input_tokens": 9, "output_tokens": 10})

    def test_codex_requires_completed_turn_and_exact_session(self):
        result = self.call("codex", output(*CODEX), model="alpha", session=SESSION,
                           previous_usage={"input_tokens": 31, "output_tokens": 13,
                                           "cached_input_tokens": 35})
        self.assertEqual(result, providers.Result(ANSWER, SESSION, {
            "input_tokens": 19, "output_tokens": 3}, None))
        args, cwd, _ = self.record_for("exec", "--json", "--skip-git-repo-check",
                                       "--ignore-user-config", "shell_tool", "view_image")
        self.assertNotIn("--no-subagents", args)
        self.assertNotIn("--no-read-memories", args)
        self.assertEqual(args[args.index("-C") + 1], cwd)
        self.assertEqual(args[-3:], ["resume", SESSION, "-"])
        self.assertEqual(args[args.index("--sandbox") + 1], "read-only")
        self.assertEqual(args[args.index("-c") + 1], 'approval_policy="never"')
        self.assertNotIn("--ask-for-approval", args)

    def test_codex_usage_ignores_warnings_and_missing_resume_baseline(self):
        warning = {"type": "item.completed", "item": {"type": "error", "severity": "warning"}}
        result = self.call("codex", output(CODEX[0], warning, *CODEX[1:]))
        self.assertEqual(result.usage, CODEX[-1]["usage"])
        self.record_for("--no-subagents", "--no-read-memories", 'approval_policy="never"')
        resumed = self.call("codex", output(*CODEX), session=SESSION)
        self.assertEqual(resumed.usage, {})

    def test_codex_model_reroute_is_a_mismatch_even_inside_a_warning(self):
        item = {"type": "error", "message": "model rerouted: a -> b", "severity": "warning"}
        data = output(*CODEX[:2], {"type": "item.completed", "item": item}, *CODEX[2:])
        with self.assertRaises(providers.SessionMismatch):
            self.call("codex", data)

    def test_invalid_counts_are_unknown_and_real_zero_is_retained(self):
        result = self.call("claude", output(dict(CLAUDE, modelUsage={}, usage={
            "input_tokens": True, "output_tokens": 0,
            "cache_creation_input_tokens": -1, "cache_read_input_tokens": "9"})))
        self.assertEqual(result.usage, {"output_tokens": 0})
        self.assertIsNone(result.model)
        args, _, _ = self.record_for()
        self.assertNotIn("--model", args)
        self.assertNotIn("--resume", args)

    def test_validation_and_missing_binaries_do_not_dispatch(self):
        for key, invalid in (("model", "--help"), ("model", "two words"), ("model", ""),
                             ("session", "--help"), ("session", "last"),
                             ("session", "1234567"), ("timeout", 0)):
            with self.subTest(key=key, invalid=invalid), self.assertRaises(providers.ProviderError):
                providers.invoke("claude", PROMPT, **{key: invalid})
        for name in ("claude", "codex", "copilot"):
            self.assertEqual(providers.resolve(name), str(self.root / name))
            (self.root / name).unlink()
            with self.assertRaises(providers.ProviderError):
                providers.resolve(name)
        with self.assertRaises(providers.ProviderError):
            providers.resolve(sys.executable)
        self.assertFalse(self.record.exists())

    def test_platform_preflight_refuses_unsupported_process_controls(self):
        with patch.object(os, "name", "nt"), self.assertRaises(providers.ProviderError):
            providers.resolve("codex")
        self.assertFalse(self.record.exists())

    def test_wrong_session_fails_on_every_cli(self):
        for name, data in (("codex", output(*CODEX)), ("claude", output(CLAUDE)),
                           ("copilot", output(*COPILOT))):
            with self.subTest(name=name), self.assertRaisesRegex(
                    providers.SessionMismatch, "different session"):
                self.call(name, data, session=OTHER)

    def test_never_accept_partial_failed_mixed_or_empty_output(self):
        cases = {
            "claude": [
                b"", b"[]", b"\xff", b'{"is_error":true,' + output(CLAUDE)[1:],
                output(dict(CLAUDE, extra=float("nan"))),
                output(CLAUDE, CLAUDE), output(dict(CLAUDE, session_id="--help")),
                output(dict(CLAUDE, is_error=True)), output(dict(CLAUDE, result="  ")),
                output(dict(CLAUDE, subtype="error_max_turns")),
                output(dict(CLAUDE, stop_reason="max_tokens")),
            ],
            "codex": [
                output(*CODEX[:-1]), output(*CODEX[:3], CODEX[-1]),
                output(*CODEX[:2], {"type": "error"}, *CODEX[2:]),
                output(*CODEX[:2], {"type": "turn.failed"}, *CODEX[2:]),
                output(*CODEX[:2], {"type": "item.completed", "item": {
                    "type": "error", "message": "model rerouted"}}, *CODEX[2:]),
                output(*CODEX, *CODEX), output(*CODEX) + b"\nunstructured",
                output(*CODEX[:2], COPILOT[4], *CODEX[2:]),
            ],
            "copilot": [
                output(*COPILOT[:-1]), output(COPILOT[1], COPILOT[-1]),
                output(*COPILOT[:-1], dict(COPILOT[-1], exitCode=3)),
                output(*COPILOT[:-1], dict(COPILOT[-1], sessionId=OTHER)),
                output({"type": "session.error", "data": {}}, *COPILOT),
                output(*COPILOT[:-1], {"type": "model.call_final_result",
                                       "data": {"result": "error"}}, COPILOT[-1]),
                output(*COPILOT[:-1], {"type": "model.call_finished",
                                       "data": {"outcome": "rejected"}}, COPILOT[-1]),
                output(*COPILOT, *COPILOT),
                output(*COPILOT[:4], COPILOT[3], *COPILOT[4:]),
                output(*COPILOT[:3], {"type": "item.completed", "data": {}}, *COPILOT[3:]),
            ],
        }
        for provider, examples in cases.items():
            for index, data in enumerate(examples):
                with self.subTest(provider=provider, index=index), self.assertRaises(
                        providers.ProviderError):
                    self.call(provider, data)

    def test_nonzero_exit_and_overflow_discard_output_and_diagnostics(self):
        with patch.dict(os.environ, STATUS="3"):
            with self.assertRaises(providers.ProviderError) as failure:
                self.call("claude", output(CLAUDE))
        self.assertNotIn("private diagnostics", str(failure.exception))
        self.assertNotIn(ANSWER, str(failure.exception))
        with self.assertRaisesRegex(providers.ProviderError, "limit"):
            self.call("codex", b"x" * (providers.MAX_OUTPUT + 1))

    def test_cancellation_before_and_during_dispatch(self):
        stop = Event()
        stop.set()
        with self.assertRaisesRegex(providers.ProviderError, "cancelled"):
            self.call("codex", b"", cancelled=stop)
        self.assertFalse(self.record.exists())
        stop.clear()
        clock = Timer(0.3, stop.set)
        clock.start()
        self.addCleanup(clock.cancel)
        with patch.dict(os.environ, BLOCK="1"):
            with self.assertRaisesRegex(providers.ProviderError, "cancelled"):
                self.call("claude", b"", cancelled=stop, timeout=4)
        self.assertTrue(self.record.exists())

    def test_timeout_kills_descendant_holding_the_pipe_open(self):
        start = time.monotonic()
        with patch.dict(os.environ, BLOCK="1"):
            with self.assertRaisesRegex(providers.ProviderError, "timed out"):
                self.call("claude", b"", timeout=1)
        self.assertLess(time.monotonic() - start, 5)
        with (self.root / "lock").open() as lock:
            # Give the kernel time to deliver SIGKILL and release this lock.
            while True:
                try:
                    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    if time.monotonic() - start > 3:
                        self.fail("the child is still running")
                    time.sleep(0.01)
        self.record_for()


if __name__ == "__main__":
    unittest.main()
