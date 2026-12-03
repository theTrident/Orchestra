#!/usr/bin/env python3
"""Codex JSONL fixture with two workers and a file-controlled, interruptible delivery."""
import json
import os
from pathlib import Path
import signal
import sys
import time


def emit(kind, **payload):
    print(json.dumps({"type": kind, **payload}), flush=True)


# Match CLI launchers that replace or close non-standard file descriptors.
os.closerange(3, 2048)
prompt = sys.stdin.read()
context = json.loads(prompt.split("Turn context (JSON)\n", 1)[1])
role = context.get("worker", "lead")
thread = "fixture-" + role
emit("thread.started", thread_id=thread)
emit("turn.started")
with Path("turns.jsonl").open("a") as log:
    print(json.dumps({"role": role, "pid": os.getpid(), "resumed": "resume" in sys.argv}), file=log)

if role == "lead":
    jobs = [{"worker": name, "instruction": name, "inputs": []} for name in ("fast", "slow")]
    answer = {"action": "delegate", "message": "Dispatch two synthetic jobs", "jobs": jobs, "options": [], "recommendation": ""}
    if context.get("team_size") == 0:
        assert {"features.multi_agent=false", "features.multi_agent_v2=false"} <= set(sys.argv)
        if len(context["goals"]) == 1 and not context["decisions"]:
            answer.update(action="ask", message="Which sample?", jobs=[], options=["Amber", "Blue"])
        else:
            answer.update(action="finish", message="Solo receipt", jobs=[])
    elif "live_review" in context:
        answer.update(action="adjust", message="Use the fast receipt", jobs=[
            {"worker":"slow", "instruction":context["operator_updates"][-1], "inputs":["@fast"]}])
    elif len(context["goals"]) > 1:
        answer.update(action="finish", message="Queued order verified", jobs=[])
    elif context["tasks"]:
        assert {task["result"]["summary"] for task in context["tasks"]} == {"fast", "slow"}
        if Path("ask-after-workers").is_file() and not context["decisions"]:
            answer.update(action="ask", message="Which receipt?", options=["First", "Second"], jobs=[])
        else:
            answer.update(action="finish", message="Both jobs delivered", jobs=[])
else:
    emit("item.started", item={"type":"command_execution", "command":"printf fixture-count"})
    if role == "slow" and not Path("release").exists():
        if Path("ignore-term").is_file():
            signal.signal(signal.SIGTERM, signal.SIG_IGN)
        Path("waiting").write_text(str(os.getpid()))
        timeout = time.monotonic() + 25
        while not Path("release").exists() and time.monotonic() < timeout:
            time.sleep(0.02)
    answer = {"outcome": "done", "summary": role, "evidence": [role]}
    if role == "slow" and Path("partial-delivery").is_file():
        del answer["summary"]
    emit("item.completed", item={"type":"command_execution", "command":"printf fixture-count",
                                 "exit_code":0, "aggregated_output":"fixture-count"})
emit("item.completed", item={"type": "agent_message", "text": json.dumps(answer)})
emit("turn.completed")
