"""One private, noninteractive native CLI call. Never retry a dispatch here."""

from dataclasses import dataclass, field
import io
import json
import os
import re
import selectors
import shutil
import signal
import stat
import subprocess
import tempfile
from threading import Event
import time

import exchange


PROVIDERS = ("claude", "copilot", "codex")
MAX_OUTPUT = 4 * 1024 * 1024
_MODEL = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:/+\[\]-]{0,127}")
_SESSION = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}", re.I)


class ProviderError(ValueError):
    """Safe to report. A failed invocation can still have reached the provider."""


class InvalidReply(ProviderError):
    """The provider completed the request but returned unusable Markdown."""

    def __init__(self, session: str, model: str | None, usage: dict[str, int]):
        super().__init__("provider completed the request with invalid Markdown")
        self.session = session
        self.model = model
        self.usage = usage


class SessionMismatch(ProviderError):
    """The provider identified a different session or rerouted a model."""


@dataclass(frozen=True)
class Result:
    text: str = field(repr=False)
    session: str
    usage: dict[str, int]
    model: str | None


def validate_model(value: str | None) -> None:
    if value is not None and (not isinstance(value, str) or not _MODEL.fullmatch(value)):
        raise ProviderError("invalid provider model")


def _reported_model(current, name):
    if name is None or name == "":
        return current
    if not isinstance(name, str) or not _MODEL.fullmatch(name):
        raise SessionMismatch("provider returned an invalid model identifier")
    if current is not None and current != name:
        raise SessionMismatch("provider reported conflicting model identifiers")
    return name


def _aggregate_model(metrics):
    # Multi-model session totals can include auxiliary calls and older turns.
    # Only a single named model identifies the responder.
    if metrics is None:
        return None
    if not isinstance(metrics, dict):
        _reject()
    names = [_reported_model(None, name) for name in metrics if name]
    return names[0] if len(names) == 1 else None


def validate_session(value: str) -> None:
    # Never pass a name, a prefix, a transcript path or a latest-session selector.
    if not isinstance(value, str) or not _SESSION.fullmatch(value):
        raise ProviderError("expected a provider session UUID")


def resolve(provider: str) -> str:
    if os.name != "posix":
        raise ProviderError("provider dispatch requires POSIX process groups and selectable pipes")
    if provider not in PROVIDERS:
        raise ProviderError("unsupported provider")
    path = shutil.which(provider)
    if not path or not os.path.isabs(path):
        raise ProviderError(f"{provider} needs an executable on an absolute PATH entry")
    return path


def _command(provider, cwd, model, session):
    args = [resolve(provider)]
    selected = ["--model", model] if model else []
    if provider == "claude":
        args += ["-p", "--output-format", "json", "--safe-mode", "--tools", "",
                 "--strict-mcp-config", "--disallowedTools", "mcp__*",
                 "--permission-mode", "dontAsk", *selected]
        if session:
            args += ["--resume", session]
    elif provider == "copilot":
        # Piped stdin selects prompt mode. -p itself requires text in argv.
        args += ["--output-format", "json", "--available-tools", "",
                 "--deny-tool", "shell,write,read,url,memory", "--disable-builtin-mcps",
                 "--no-ask-user", "--no-custom-instructions", "--no-auto-update",
                 "--sync-session=off", "-C", cwd, "--usage-output-file",
                 os.path.join(cwd, "usage.json"), *selected]
        if session:
            args.append("--resume=" + session)
    else:
        # Sandbox is an exec option, not an exec resume option.
        # Set policy on exec itself. The top-level approval flag can leave
        # noninteractive runs using on-request behavior.
        args += ["exec", "--json", "-c", 'approval_policy="never"', "--sandbox", "read-only",
                 "--skip-git-repo-check", "--ignore-user-config", "--web-search", "disabled",
                 "-C", cwd, "--disable", "shell_tool", "--disable", "view_image", *selected]
        if session:
            args += ["resume", session]
        else:
            # Codex rejects these switches on resume, including before the subcommand.
            args += ["--no-subagents", "--no-read-memories"]
        args.append("-")
    return args


def _communicate(proc, prompt, timeout, cancelled):
    """Bound both pipe directions, even if a descendant retains a pipe after exit."""
    end = time.monotonic() + timeout
    pending = memoryview(prompt)
    output = bytearray()
    with selectors.DefaultSelector() as selector:
        selector.register(proc.stdin, selectors.EVENT_WRITE)
        selector.register(proc.stdout, selectors.EVENT_READ)
        while True:
            if cancelled and cancelled.is_set():
                raise ProviderError("provider invocation cancelled")
            remaining = end - time.monotonic()
            if remaining <= 0:
                raise ProviderError("provider timed out")
            wait = min(remaining, 0.1) if cancelled else remaining
            if not selector.get_map():
                try:
                    if proc.wait(timeout=wait):
                        raise ProviderError("provider exited unsuccessfully")
                    return output.decode("utf-8")
                except subprocess.TimeoutExpired:
                    continue
            for key, _ in selector.select(wait):
                if key.fileobj is proc.stdin:
                    pending = pending[os.write(key.fd, pending[:4096]):]
                    if not pending:
                        selector.unregister(proc.stdin)
                        proc.stdin.close()
                else:
                    chunk = os.read(key.fd, 65536)
                    if not chunk:
                        selector.unregister(proc.stdout)
                    output.extend(chunk)
                    if len(output) > MAX_OUTPUT:
                        raise ProviderError("provider output exceeds limit")


def _run(args, cwd, prompt, timeout, cancelled):
    env = dict(os.environ, PWD=cwd)
    for name in ("COPILOT_ALLOW_ALL", "COPILOT_ASSISTED_APPROVAL",
                 "GITHUB_COPILOT_PROMPT_MODE_EXTENSIONS"):
        env.pop(name, None)
    with subprocess.Popen(args, cwd=cwd, env=env, start_new_session=True,
                          stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                          stderr=subprocess.DEVNULL, bufsize=0) as proc:
        try:
            return _communicate(proc, prompt, timeout, cancelled)
        except BaseException:
            if proc.returncode is None:
                try:
                    os.killpg(proc.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
            raise


def _reject(*_):
    raise ProviderError("provider returned invalid or incomplete output")


def _unique(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        _reject()
    return obj


def _event(raw):
    event = json.loads(raw, object_pairs_hook=_unique, parse_constant=_reject)
    if not isinstance(event, dict) or not isinstance(event.get("type"), str):
        _reject()
    if event.get("error") or event.get("errors") or event.get("is_error"):
        raise ProviderError("provider reported a failure")
    return event


def _counts(data, keys):
    """Keep reported zeroes. Missing, invalid and unreported values stay unknown."""
    if not isinstance(data, dict):
        return {}
    return {key: data[name] for name, key in keys.items()
            if type(data.get(name)) is int and 0 <= data[name] < 2**63}


def _delta(usage, previous):
    # Native CLIs can restore cumulative thread counters on resume. Require
    # a known baseline for each metric and drop counters that have reset.
    if previous is None:
        return usage
    return {key: value - previous[key] for key, value in usage.items()
            if key in previous and 0 <= previous[key] <= value}


def _claude(raw):
    event = _event(raw)
    if (event["type"] != "result" or event.get("subtype") != "success"
            or event.get("is_error") is not False or event.get("api_error_status")
            or event.get("stop_reason") not in (None, "end_turn", "stop_sequence")):
        _reject()
    # modelUsage can include history restored on resume. Only use it for names.
    model = _aggregate_model(event.get("modelUsage"))
    usage = _counts(event.get("usage"), {
        "input_tokens": "input_tokens", "output_tokens": "output_tokens",
        "cache_read_input_tokens": "cached_input_tokens",
        "cache_creation_input_tokens": "cache_creation_input_tokens",
    })
    return Result(event.get("result"), event.get("session_id"), usage, model)


def _codex_events(events):
    # The CLI can emit startup warnings before the turn starts.
    for event in events:
        if event["type"] == "item.completed":
            item = event.get("item")
            if isinstance(item, dict) and item.get("type") == "error":
                if str(item.get("message")).startswith("model rerouted:"):
                    raise SessionMismatch("provider reported a model reroute")
                if item.get("severity") == "warning":
                    continue
                _reject()
        yield event


def _codex(events, previous):
    events = _codex_events(events)
    header = next(events, {})
    if header.get("type") != "thread.started" or next(events, {}).get("type") != "turn.started":
        _reject()
    text = usage = None
    for event in events:
        if usage is not None:
            _reject()
        kind = event["type"]
        if kind == "turn.completed":
            usage = _counts(event.get("usage"), {
                "input_tokens": "input_tokens", "output_tokens": "output_tokens",
                "cached_input_tokens": "cached_input_tokens",
                "cache_write_input_tokens": "cache_creation_input_tokens",
                "reasoning_output_tokens": "reasoning_output_tokens",
            })
        elif kind in ("item.started", "item.updated", "item.completed"):
            item = event.get("item")
            if not isinstance(item, dict) or not item.get("type"):
                _reject()
            if kind == "item.completed" and item["type"] == "agent_message":
                text = item.get("text") if item.get("phase") in (None, "final_answer") else None
        else:
            _reject()
    if usage is None:
        _reject()
    return Result(text, header.get("thread_id"), _delta(usage, previous), None)


def _copilot_report(cwd):
    # Never read arbitrary paths from provider stdout. The report is optional
    # and lives only for this call, in its freshly created private directory.
    try:
        fd = os.open(os.path.join(cwd, "usage.json"), os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return {}
    try:
        info = os.fstat(fd)
        if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
                or info.st_uid != os.getuid() or info.st_size > MAX_OUTPUT):
            _reject()
        raw = os.read(fd, MAX_OUTPUT + 1)
        if len(raw) != info.st_size:
            _reject()
    finally:
        os.close(fd)
    report = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique, parse_constant=_reject)
    if not isinstance(report, dict) or not isinstance(report.get("modelMetrics", {}), dict):
        _reject()
    return report.get("modelMetrics", {})


def _add_copilot_usage(usage, data):
    counts = _counts(data, {
        "inputTokens": "input_tokens", "outputTokens": "output_tokens",
        "cacheReadTokens": "cached_input_tokens",
        "cacheWriteTokens": "cache_creation_input_tokens",
        "reasoningTokens": "reasoning_output_tokens",
    })
    # Report a total only when every contributing call reported that metric.
    if usage is None:
        return counts
    return {key: usage[key] + counts[key] for key in usage.keys() & counts.keys()}


def _copilot(events, previous, report):
    session = answer = receipt = usage = messages = None
    metrics = {}
    checkpoint = {}
    final = False
    model = None
    seen = set()
    for event in events:
        if receipt is not None:
            _reject()
        kind = event["type"]
        if kind == "result":
            code = event.get("exitCode")
            if type(code) is not int or code != 0:
                _reject()
            receipt = event.get("sessionId")
            validate_session(receipt)
            if session and session != receipt:
                raise SessionMismatch("provider returned a different session")
            continue
        data = event.get("data")
        if (not isinstance(data, dict)
                or ("." not in kind and kind != "prompt_cache_prefix_change")
                or kind.startswith(("item.", "turn.", "thread."))):
            _reject()
        if (kind in ("session.error", "assistant.error")
                or (kind == "model.call_finished" and data.get("outcome") != "success")
                or data.get("aborted") or data.get("shutdownType") == "error"):
            _reject()
        nested = (event.get("agentId") or data.get("parentToolCallId")
                  or data.get("initiator") in ("sub-agent", "subagent"))
        if not nested and kind in (
                "assistant.message", "assistant.usage", "model.call_final_result"):
            model = _reported_model(model, data.get("model"))
        if kind == "session.start":
            if session is not None:
                _reject()
            session = data.get("sessionId")
            validate_session(session)
        elif kind == "model.call_final_result":
            if data.get("result") != "success":
                _reject()
        elif kind == "assistant.message":
            if nested:
                continue
            messages = _add_copilot_usage(messages, {"outputTokens": data.get("outputTokens")})
            checkpoint = {}
            final = not data.get("toolRequests") and data.get("phase") in (
                None, "response", "final_answer")
            answer = data.get("content") if final else None
        elif kind == "assistant.usage":
            if data.get("contentFilterTriggered") or data.get("finishReason") in (
                    "length", "content_filter"):
                _reject()
            if "id" in event:
                if event["id"] in seen:
                    _reject()
                seen.add(event["id"])
            usage = _add_copilot_usage(usage, data)
        elif kind == "session.shutdown" and "modelMetrics" in data:
            metrics = data["modelMetrics"]
            model = _reported_model(model, _aggregate_model(metrics))
        elif kind == "session.usage_checkpoint" and final:
            # A checkpoint before the reply can describe a previous turn.
            snapshot = data.get("accountingSnapshot")
            if isinstance(snapshot, dict) and isinstance(snapshot.get("modelMetrics"), dict):
                checkpoint = snapshot["modelMetrics"]
    if receipt is None:
        _reject()
    model = _reported_model(model, _aggregate_model(report))
    metrics = report or metrics
    # A checkpoint is a fallback. It must agree with the responder, whose
    # identity may have arrived later in the event stream.
    if not metrics and (model is None or checkpoint.keys() == {model}):
        metrics = checkpoint
    if model is None:
        model = _aggregate_model(metrics)
    if not usage and metrics:
        # Never add agentMetrics, checkpoints or per-call events to the same totals.
        usage = None
        for metric in metrics.values():
            data = metric.get("usage") if isinstance(metric, dict) else None
            usage = _add_copilot_usage(usage, data)
        usage = _delta(usage, previous)
    # A message may report its own output count even with no usage events.
    usage = (messages or {}) | (usage or {})
    return Result(answer, receipt, usage, model)


def invoke(provider: str, prompt: str, *, session: str | None = None,
           model: str | None = None, timeout: int = 300, cancelled: Event | None = None,
           previous_usage: dict[str, int] | None = None) -> Result:
    validate_model(model)
    if session is not None:
        validate_session(session)
    if type(timeout) is not int or not 1 <= timeout <= 86400:
        raise ProviderError("invalid provider timeout")
    if not isinstance(prompt, str) or not prompt.strip():
        raise ProviderError("invalid provider prompt")
    if cancelled and cancelled.is_set():
        raise ProviderError("provider invocation cancelled")
    try:
        # Ignore a TMPDIR that might point into the checkout or the council exchange.
        with tempfile.TemporaryDirectory(prefix="council-provider-", dir="/tmp") as cwd:
            args = _command(provider, cwd, model, session)
            raw = _run(args, cwd, prompt.encode("utf-8"), timeout, cancelled)
            if provider == "copilot":
                report = _copilot_report(cwd)
        if provider == "claude":
            result = _claude(raw)
        else:
            events = (_event(line) for line in io.StringIO(raw) if line.strip())
            previous = (previous_usage or {}) if session else None
            if provider == "codex":
                result = _codex(events, previous)
            else:
                result = _copilot(events, previous, report)
        validate_session(result.session)
        if session and session != result.session:
            raise SessionMismatch("provider returned a different session")
        try:
            exchange.markdown_bytes(result.text)
        except ValueError:
            invalid = InvalidReply(result.session, result.model, result.usage)
        else:
            return result
        # Raise outside the handler so a Unicode exception cannot retain the reply.
        raise invalid
    except ProviderError:
        raise
    except OSError:
        raise ProviderError("provider process or working directory unavailable") from None
    except (ValueError, TypeError, RecursionError):
        raise ProviderError("provider returned invalid or incomplete output") from None
