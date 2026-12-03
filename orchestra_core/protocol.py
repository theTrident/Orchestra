"""The only model-controlled operations understood by the scheduler."""
import re

from .coordination import plan_jobs
from .evidence import describe_issues, review_issues
from .store import WorkflowError


def obj(properties):
    return {"type": "object", "properties": properties, "required": list(properties), "additionalProperties": False}


def array(items):
    return {"type": "array", "items": items}


TEXT = {"type": "string"}
RESOURCE_ACCESS = obj({"read": array(TEXT), "write": array(TEXT)})
CRITERION = obj({"criterion": TEXT, "files": array(TEXT), "decisions": array(TEXT)})
JOB = obj({"worker": TEXT, "instruction": TEXT, "inputs": array(TEXT),
           "resources": RESOURCE_ACCESS, "acceptance": array(CRITERION), "recheck": TEXT})
LEAD = obj({"action": {"type": "string", "enum": ["delegate", "ask", "finish", "finish_incomplete", "adjust", "recall"]},
            "message": TEXT, "references": array(TEXT), "jobs": array(JOB), "options": array(TEXT), "recommendation": TEXT})
CHECK = obj({"criterion": TEXT, "outcome": {"type": "string", "enum": ["pass", "fail", "not_run"]},
             "observation": TEXT})
WORKER = obj({"outcome": {"type": "string", "enum": ["done", "needs_input", "checkpoint", "ask_peer", "use_delivery"]},
              "summary": TEXT, "evidence": array(TEXT), "peer": TEXT, "checks": array(CHECK)})


def shape(value, schema):
    kind = schema["type"]
    if kind == "object":
        return (isinstance(value, dict) and value.keys() == schema["properties"].keys()
                and all(shape(value[k], v) for k, v in schema["properties"].items()))
    if kind == "array":
        return isinstance(value, list) and all(shape(x, schema["items"]) for x in value)
    return isinstance(value, str) and ("enum" not in schema or value in schema["enum"])


def validate_lead(action, state, live=False):
    if isinstance(action, dict):
        action = {"references": [], **action}
    if isinstance(action, dict) and isinstance(action.get("jobs"), list):
        # Older providers and local commands only supplied worker, instruction, and inputs.
        jobs = [{"resources": {"read": [], "write": []}, "acceptance": [], "recheck": "", **job}
                if isinstance(job, dict) else job for job in action["jobs"]]
        action = dict(action, jobs=jobs)
    if not shape(action, LEAD) or not action["message"].strip():
        raise WorkflowError("The lead returned an invalid action")
    jobs = action["jobs"]
    if action["action"] == "recall":
        if not action["references"] or jobs or action["options"] or action["recommendation"]:
            raise WorkflowError("A recall action needs record references and no jobs, options or recommendation.")
        return {}
    if action["references"]:
        raise WorkflowError("Use references only with the recall action.")
    if (action["action"] == "adjust") != live:
        raise WorkflowError("Use adjust during live review, and delegate, ask or finish during planning")
    if not live and bool(jobs) != (action["action"] == "delegate"):
        raise WorkflowError("A delegate action requires at least one job. Other actions must have an empty jobs array.")
    if action["action"] in ("finish", "finish_incomplete"):
        issues = review_issues(state)
        if issues and action["action"] == "finish":
            raise WorkflowError("Acceptance still requires review. Delegate with recheck set to the affected task ID, "
                                "ask the operator, or finish_incomplete.\n" + describe_issues(issues))
        if not issues and action["action"] == "finish_incomplete":
            raise WorkflowError("Use finish_incomplete only for an outstanding acceptance issue.")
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
    if isinstance(reply, dict):
        reply = {"checks": [], **reply}
    if isinstance(reply, dict) and "peer" not in reply and reply.get("outcome") in ("done", "needs_input"):
        reply = dict(reply, peer="")
    if (not shape(reply, WORKER) or not reply["summary"].strip()
            or any(not check["observation"].strip() for check in reply["checks"])
            or bool(reply["peer"].strip()) != (reply["outcome"] in ("ask_peer", "use_delivery"))):
        raise WorkflowError("The worker returned an incomplete delivery")
