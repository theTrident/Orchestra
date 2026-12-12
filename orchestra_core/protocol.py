"""The only model-controlled operations understood by the scheduler."""
from graphlib import TopologicalSorter
from pathlib import Path

from .coordination import plan_jobs
from .evidence import describe_issues, review_issues
from .resources import combine_resources, conflicts
from .store import WORKER_NAME, WorkflowError


def obj(properties):
    return {"type": "object", "properties": properties, "required": list(properties), "additionalProperties": False}


def array(items):
    return {"type": "array", "items": items}


TEXT = {"type": "string"}
RESOURCE_ACCESS = obj({"read": array(TEXT), "write": array(TEXT)})
CRITERION = obj({"criterion": TEXT, "files": array(TEXT), "decisions": array(TEXT)})
JOB = obj({"worker": TEXT, "instruction": TEXT, "inputs": array(TEXT),
           "resources": RESOURCE_ACCESS, "acceptance": array(CRITERION), "recheck": TEXT,
           "verify_outputs_of": array(TEXT)})
LEAD = obj({"action": {"type": "string", "enum": ["delegate", "ask", "finish", "finish_incomplete", "adjust", "recall"]},
            "message": TEXT, "references": array(TEXT), "jobs": array(JOB), "options": array(TEXT), "recommendation": TEXT})
CHECK = obj({"criterion": TEXT, "outcome": {"type": "string", "enum": ["pass", "fail", "not_run"]},
             "observation": TEXT})
NOTICE = obj({"recipient": TEXT, "text": TEXT})
WORKER = obj({"outcome": {"type": "string", "enum": ["done", "needs_input", "checkpoint", "ask_peer", "use_delivery"]},
              "summary": TEXT, "evidence": array(TEXT), "peer": TEXT, "checks": array(CHECK), "notices": array(NOTICE)})
WORKER_WITH_READS = obj({**WORKER["properties"], "references": array(TEXT),
                         "outcome": dict(type="string", enum=[*WORKER["properties"]["outcome"]["enum"], "read_inputs"])})


def shape(value, schema):
    kind = schema["type"]
    if kind == "object":
        return (isinstance(value, dict) and value.keys() == schema["properties"].keys()
                and all(shape(value[k], v) for k, v in schema["properties"].items()))
    if kind == "array":
        return isinstance(value, list) and all(shape(x, schema["items"]) for x in value)
    return isinstance(value, str) and ("enum" not in schema or value in schema["enum"])


def _assign_verifiers(state, jobs, planned, live):
    """Assign checks on a producer's mutable files to a declared downstream verifier."""
    verifying = [job for job in jobs if job["verify_outputs_of"]]
    if not verifying:
        return
    previous_ids = {t["id"] for t in state["tasks"]}
    fresh = {t["worker"]: t for t in planned.values()
             if t["id"] not in previous_ids}
    graph = {tid: t["inputs"] for tid, t in planned.items()}
    ancestors = {}
    for tid in TopologicalSorter(graph).static_order():
        deps = graph.get(tid, ())
        ancestors[tid] = set(deps).union(*(ancestors[ref] for ref in deps))

    for job in verifying:
        verifier = fresh.get(job["worker"])
        if live or not verifier:
            raise WorkflowError("Use verify_outputs_of when dispatching new jobs together.")
        claims = verifier.get("resources", {})
        for worker in job["verify_outputs_of"]:
            writer = fresh.get(worker.removeprefix("@"))
            if not writer or writer["id"] not in ancestors[verifier["id"]]:
                raise WorkflowError(f"Verifier {job['worker']} needs a dependency on the new producer {worker}.")
            assigned = False
            for check in writer.get("acceptance", []):
                label = check["criterion"]
                files = combine_resources(state["workspace"], {}, {}, check["files"])
                if not conflicts(writer.get("resources", {}), files):
                    continue
                if label in writer.get("output_verifiers", {}):
                    raise WorkflowError(f"Choose one owner for {worker}'s output check {label!r}.")
                if conflicts(claims, files) or not all(
                        any(Path(name).is_relative_to(root) for root in claims.get("read", []))
                        for name in files["read"]):
                    raise WorkflowError(f"Verifier {job['worker']} must declare read access to every file "
                                        f"and leave that scope read-only for {worker}'s check {label!r}.")
                for tid, other in planned.items():
                    if (tid in (writer["id"], verifier["id"]) or tid in ancestors[writer["id"]]
                            or verifier["id"] in ancestors[tid]):
                        continue
                    if conflicts(other.get("resources", {}), files):
                        raise WorkflowError(f"Order {other['worker']}'s writes before {worker} or after "
                                            f"{job['worker']} to preserve the output for {label!r}.")
                existing = verifier.setdefault("acceptance", [])
                same = next((c for c in existing if c["criterion"] == label), None)
                if same is not None and same != check:
                    raise WorkflowError(f"Give {job['worker']}'s different acceptance scopes distinct labels: {label!r}.")
                if same is None:
                    existing.append(check)
                writer.setdefault("output_verifiers", {})[label] = verifier["id"]
                assigned = True
            if not assigned:
                raise WorkflowError(f"No criteria on {worker} cover its declared writes. Declare the output file and "
                                    "its acceptance scope, or remove this producer from verify_outputs_of.")


def validate_lead(action, state, live=False):
    if isinstance(action, dict):
        action = {"references": [], **action}
    if isinstance(action, dict) and isinstance(action.get("jobs"), list):
        # Older providers and local commands only supplied worker, instruction, and inputs.
        jobs = [{"resources": {"read": [], "write": []}, "acceptance": [], "recheck": "",
                 "verify_outputs_of": [], **job}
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
        if not WORKER_NAME.fullmatch(name) or name in names or not job["instruction"].strip():
            raise WorkflowError("Invalid worker name, instruction, or input task IDs. Each worker can receive one job per batch.")
        names.add(name)
    size = state.get("team_size")
    if size is not None:
        configured = state.get("worker_backends")
        if configured and names.difference(configured):
            raise WorkflowError("Assign jobs to the configured workers: " + ", ".join(configured))
        if size == 0 and jobs:
            raise WorkflowError("Solo mode uses the lead session. Complete the task directly or ask the operator.")
        roster = set(state["workers"])
        if not roster and (jobs or action["action"] == "finish") and len(names) != size:
            raise WorkflowError(f"The operator requested exactly {size} workers in the first dispatch")
        if len(roster | names) > size:
            raise WorkflowError(f"Reuse the existing team of {size} named workers")
    planned = plan_jobs(state, jobs, live) if jobs else {}
    _assign_verifiers(state, jobs, planned, live)
    return planned


def validate_worker(reply, available=()):
    if isinstance(reply, dict):
        reply = {"checks": [], "notices": [], **reply}
        if available:
            reply.setdefault("references", [])
    if isinstance(reply, dict) and "peer" not in reply and reply.get("outcome") in ("done", "needs_input"):
        reply = dict(reply, peer="")
    if (not shape(reply, WORKER_WITH_READS if available else WORKER) or not reply["summary"].strip()
            or any(not check["observation"].strip() for check in reply["checks"])
            or bool(reply["peer"].strip()) != (reply["outcome"] in ("ask_peer", "use_delivery"))):
        raise WorkflowError("The worker returned an incomplete delivery")
    refs = reply.get("references", [])
    if reply["outcome"] == "read_inputs":
        if not refs or len(refs) != len(set(refs)) or not set(refs).issubset(available):
            raise WorkflowError("Request only distinct task IDs from available_evidence.")
        if reply["checks"] or reply["notices"] or reply["evidence"]:
            raise WorkflowError("An input request cannot submit checks, notices or evidence.")
    elif refs:
        raise WorkflowError("Use references only with read_inputs.")
    if any(not notice["recipient"].strip() or not notice["text"].strip() for notice in reply["notices"]):
        raise WorkflowError("Each notice needs a worker name and a message")
