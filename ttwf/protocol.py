"""The only model-controlled operations understood by the scheduler."""
import re

from .coordination import plan_jobs
from .store import WorkflowError


def obj(properties):
    return {"type": "object", "properties": properties, "required": list(properties), "additionalProperties": False}


def array(items):
    return {"type": "array", "items": items}


TEXT = {"type": "string"}
JOB = obj({"worker": TEXT, "instruction": TEXT, "inputs": array(TEXT)})
LEAD = obj({"action": {"type": "string", "enum": ["delegate", "ask", "finish", "adjust"]},
            "message": TEXT, "jobs": array(JOB), "options": array(TEXT), "recommendation": TEXT})
WORKER = obj({"outcome": {"type": "string", "enum": ["done", "needs_input", "checkpoint", "ask_peer", "use_delivery"]},
              "summary": TEXT, "evidence": array(TEXT), "peer": TEXT})


def shape(value, schema):
    kind = schema["type"]
    if kind == "object":
        return (isinstance(value, dict) and value.keys() == schema["properties"].keys()
                and all(shape(value[k], v) for k, v in schema["properties"].items()))
    if kind == "array":
        return isinstance(value, list) and all(shape(x, schema["items"]) for x in value)
    return isinstance(value, str) and ("enum" not in schema or value in schema["enum"])


def validate_lead(action, state, live=False):
    if not shape(action, LEAD) or not action["message"].strip():
        raise WorkflowError("The lead returned an invalid action")
    jobs = action["jobs"]
    if (action["action"] == "adjust") != live:
        raise WorkflowError("Use adjust during live review, and delegate, ask or finish during planning")
    if not live and bool(jobs) != (action["action"] == "delegate"):
        raise WorkflowError("A delegate action requires at least one job. Other actions must have an empty jobs array.")
    names = set()
    for job in jobs:
        name = job["worker"]
        if not re.fullmatch(r"[\w-]{1,48}", name) or name in names or not job["instruction"].strip():
            raise WorkflowError("Invalid worker name, instruction, or input task IDs. Each worker can receive one job per batch.")
        names.add(name)
    size = state.get("team_size")
    if size is not None:
        if size == 0 and jobs:
            raise WorkflowError("Solo mode uses the lead session. Complete the task directly or ask the operator.")
        roster = set(state["workers"])
        if not roster and (jobs or action["action"] == "finish") and len(names) != size:
            raise WorkflowError(f"The operator requested exactly {size} workers in the first dispatch")
        if len(roster | names) > size:
            raise WorkflowError(f"Reuse the existing team of {size} named workers")
    return plan_jobs(state, jobs, live) if jobs else {}


def validate_worker(reply):
    if isinstance(reply, dict) and "peer" not in reply and reply.get("outcome") in ("done", "needs_input"):
        reply = dict(reply, peer="")
    if (not shape(reply, WORKER) or not reply["summary"].strip()
            or bool(reply["peer"].strip()) != (reply["outcome"] in ("ask_peer", "use_delivery"))):
        raise WorkflowError("The worker returned an incomplete delivery")
