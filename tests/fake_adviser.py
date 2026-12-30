"""Deterministic per-process CLI fixture. The test supplies a private executable path."""

import json
from pathlib import Path
import re
import sys
import time
import uuid

tool = Path(__file__)
root = tool.parent
prompt = sys.stdin.buffer.read().decode()
who, group, task = prompt.splitlines()[0].split(" | ")
seat = who[-1]
session = str(uuid.UUID(int=ord(seat)))
log = root / (group.replace("/", "-") + "-" + seat)
with log.open("a", encoding="utf-8") as stream:
    print(json.dumps({"args": sys.argv[1:], "prompt": prompt}), file=stream)
if (root / "barrier").exists():
    for _ in range(300):
        if all((root / f"proposals-{other}").exists() for other in "ABC"):
            break
        time.sleep(0.01)
    else:
        sys.exit(4)
if (root / "pause").exists():
    time.sleep(30)
if (root / f"fail-{seat}").exists():
    sys.exit("private diagnostic and content")
if (root / f"wrong-session-{seat}").exists():
    session = str(uuid.UUID(int=99))

text = f"{group} by {seat} $literal\r\n"
if group.startswith("votes/"):
    synthesis = re.search(r"^Synthesis: (.*)$", prompt, re.M)[1]
    facts = re.search(r"^Facts: (.*)$", prompt, re.M)[1]
    position = {"A": "support", "B": "accept with reservations", "C": "object"}[seat]
    if (root / f"stale-{seat}").exists():
        facts = "verified-facts/v0"
    if (root / f"ambiguous-{seat}").exists():
        position = "support\nPosition: object"
    reason = "\ufeff \n\ufeff" if (root / f"empty-reason-{seat}").exists() else f"Reason from {seat}."
    text = f"Synthesis: {synthesis}\nFacts: {facts}\nPosition: {position}\n{reason}"
if (root / f"bom-{seat}").exists():
    text = "\ufeff\ufeff\r\n"
usage = {"input_tokens": 100, "output_tokens": 20}
if tool.name in ("codex", "copilot"):
    # Cumulative totals from the original session, including earlier turns.
    history = root / f"total-{seat}"
    count = int(history.read_text()) + 1 if history.exists() else 1
    history.write_text(str(count))
    usage = {key: value * count for key, value in usage.items()}
if tool.name == "codex":
    records = [
        {"type": "thread.started", "thread_id": session},
        {"type": "turn.started"},
        {"type": "item.completed", "item": {"type": "agent_message", "text": text}},
        {"type": "turn.completed", "usage": usage},
    ]
elif tool.name == "claude":
    records = [
        {"type": "result", "subtype": "success", "is_error": False, "session_id": session,
         "result": text, "usage": usage, "modelUsage": {"beta": {}}},
    ]
elif tool.name == "copilot":
    model = "different" if (root / "model-mismatch").exists() else "gamma"
    records = [
        {"type": "session.start", "data": {"sessionId": session}},
        {"type": "assistant.message", "data": {"content": text}},
        {"type": "session.shutdown", "data": {"shutdownType": "routine", "modelMetrics": {
            model: {"usage": {"inputTokens": 100 * count, "outputTokens": 20 * count}}
        }}},
        {"type": "result", "sessionId": session, "exitCode": 0},
    ]
    if (root / "usage-without-model").exists():
        records[2] = {"type": "assistant.usage", "data": {"inputTokens": 100, "outputTokens": 20}}
        if (root / "model-mismatch").exists():
            records[1]["data"]["model"] = model
            records.insert(2, {"type": "model.call_final_result",
                               "data": {"result": "success", "model": model}})
else:
    sys.exit(5)
for item in records:
    print(json.dumps(item))
