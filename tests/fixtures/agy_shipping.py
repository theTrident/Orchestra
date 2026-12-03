#!/usr/bin/env python3
"""Deterministic headless provider for the fictional shipping acceptance run."""
import json
import os
from pathlib import Path
import sys
import uuid


def emit(kind, payload, **fields):
    print(json.dumps({"event": kind, kind: payload, **fields}), flush=True)


def flag(key):
    return sys.argv[sys.argv.index(key) + 1]


user = json.loads(sys.stdin.readline())
assert user["event"] == "user"
_, raw = user["message"]["content"].rsplit("\nTurn context (JSON)\n", 1)
ctx = json.loads(raw)
assert ctx["workspace"] == "." and str(Path.cwd()) not in user["message"]["content"]
actor = ctx.get("worker", "lead")
memory = Path(os.environ["SHIPPING_FIXTURE_STATE"]) / actor
if memory.exists():
    assert flag("--conversation") == memory.read_text(), "Expected this actor's saved conversation"
else:
    assert "--conversation" not in sys.argv, "Unexpected conversation for a new actor"
    memory.write_text(str(uuid.uuid4()))
thread = memory.read_text()
emit("init", {"cwd": str(Path.cwd()), "tools": [], "permission_mode": "request-review"}, conversation_id=thread)
emit("step_update", {"conversation_id": thread, "state": "DONE", "step_type": "user_input", "step_index": 0})
second = len(ctx["goals"]) == 2
if actor == "lead":
    jobs = []
    options = []
    current = [t for t in ctx["tasks"] if t["assignment"] == len(ctx["goals"])]
    if not current:
        action, message = "delegate", "Count the items and send the count to packing."
        jobs = [{"worker": "count", "instruction": "Verify item count.", "inputs": []},
                {"worker": "pack", "instruction": "Calculate the cartons.", "inputs": ["@count"]}]
    elif not ctx["decisions"]:
        action, message, options = "ask", "Which carton size?", ["8", "12"]
    else:
        assert "8" in ctx["decisions"][-1]["answer"]
        pack = next(t for t in current if t["worker"] == "pack")
        action, message = "finish", pack["result"]["summary"]
    structured = dict(action=action, message=message, jobs=jobs, options=options, recommendation="")
else:
    if actor == "count":
        total = 3 * 11 + 2 * 7 + (10 if second else 0)
        summary = f"{total} items"
        if not second:
            emit("step_update", {"conversation_id": thread, "step_index": 1, "state": "DONE",
                                 "step_type": "tool", "tool_name": "invoke_subagent",
                                 "subagent_info": {"subagents": [{"conversation_id": str(uuid.uuid4()),
                                                                 "type_name": "check", "role": "Verify the count"}]}})
    else:
        fail = memory.parent / "fail-pack"
        if fail.exists():
            fail.unlink()
            emit("result", {"conversation_id": thread, "status": "ERROR", "error": "Synthetic outage."})
            sys.exit(1)
        count, = ctx["inputs"]
        assert count["worker"] == "count"
        total = int(count["result"]["summary"].split()[0])
        label = "B" if second else "A"
        summary = f"BATCH-{label}={(total + 7) // 8}"
    structured = dict(outcome="done", summary=summary, evidence=[summary], peer="")
emit("result", {"conversation_id": thread, "status": "SUCCESS", "structured_output": structured,
                "response": json.dumps(structured)})
