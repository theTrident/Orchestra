"""Plan task dependencies without changing saved deliveries."""
from graphlib import CycleError, TopologicalSorter

from .evidence import current_source, replacements, validate_contract
from .resources import combine_resources
from .store import WorkflowError


def check_dependencies(graph):
    try:
        tuple(TopologicalSorter(graph).static_order())
    except CycleError as exc:
        raise WorkflowError("Circular task dependency: " + " -> ".join(exc.args[1])) from exc


def check_plan_dependencies(state, planned, *, peer_edge=None):
    tasks = {t["id"]: t for t in state["tasks"]}
    tasks.update(planned)
    if peer_edge is None:
        check_dependencies({tid: t.get("inputs", []) for tid, t in tasks.items()})
    rechecks = [t for t in tasks.values() if t.get("supersedes") and t["status"] not in ("done", "cancelled")]
    if not rechecks:
        return
    # A previous version is context for its replacement. Ordinary inputs and
    # attributable peer replies are evidence the new delivery would rely on.
    sources = {tid: [ref for ref in t.get("inputs", []) if ref != t.get("supersedes")] for tid, t in tasks.items()}
    for msg in state.get("peer_requests", []):
        if msg.get("target_task") and (msg["status"] in ("ready", "running") or
                                      (msg["status"] == "done" and "source_revision" in msg)):
            sources[msg["requester"]].append(msg["target_task"])
    if peer_edge:
        requester, target = peer_edge
        sources[requester].append(target)
    for task in rechecks:
        lineage = set()
        previous = task.get("supersedes")
        while previous:
            lineage.add(previous)
            previous = tasks[previous].get("supersedes")
        stack = [(ref, ref) for ref in sources[task["id"]]]
        visited = set()
        conflict = None
        while stack:
            source, direct = stack.pop()
            if source in visited:
                continue
            visited.add(source)
            if source in lineage:
                conflict = (direct, source)
            stack.extend((ref, direct) for ref in sources[source])
        if conflict and (task["id"] in planned or not visited.isdisjoint(planned)):
            direct, obsolete = conflict
            raise WorkflowError(f"{task['id']} cannot use {direct} as a formal input because it relies on "
                                f"{obsolete}, a version this recheck replaces. Recall the earlier reports for context "
                                "and recheck their consumers after the revised delivery.")


def plan_jobs(state, jobs, live=False):
    tasks = state["tasks"]
    assignment = len(state["goals"])
    by_id = {t["id"]: t for t in tasks}
    latest = {t["worker"]: t for t in tasks if "worker" in t and t.get("assignment", 1) == assignment}
    named = {name: t["id"] for name, t in latest.items()}
    newer = replacements(tasks)
    planned = {}
    next_id = len(tasks) + 1
    for job in jobs:
        name = job["worker"]
        old = latest.get(name) if live else None
        if job.get("recheck"):
            old = by_id.get(job["recheck"])
            if not old or old["status"] != "done" or old["worker"] != name or old["id"] in newer:
                raise WorkflowError("Recheck a completed, unreplaced task with its original worker.")
        if old and old["status"] != "done":
            item = dict(old)
            constraints = old.get("constraints", [])
            if job["instruction"] != old["instruction"] and job["instruction"] not in constraints:
                item["constraints"] = [*constraints, job["instruction"]]
        else:
            item = dict(id=f"T{next_id}", assignment=assignment, worker=name, instruction=job["instruction"],
                        status="ready", inputs=[], result=None)
            next_id += 1
            if old:
                sources = [current_source(ref, newer) for ref in old["inputs"] if ref != old.get("supersedes")]
                item.update(supersedes=old["id"], inputs=[old["id"], *sources], instruction=old["instruction"],
                            constraints=[*old.get("constraints", []), job["instruction"]])
        criteria = {c["criterion"]: c for c in old.get("acceptance", [])} if old else {}
        requested_checks = job.get("acceptance", [])
        validate_contract(requested_checks, state)
        for check in requested_checks:
            previous = criteria.get(check["criterion"])
            if previous and previous != check:
                raise WorkflowError("Use a distinct label when adding a new acceptance scope.")
            criteria[check["criterion"]] = check
        if criteria:
            item["acceptance"] = list(criteria.values())
        requested = job.get("resources", {})
        previous = old.get("resources", {}) if old else {}
        if job.get("recheck") and requested.get("read") and not requested.get("write"):
            # A fresh, explicitly read-only turn still protects the original inputs and outputs.
            previous = {"read": [*previous.get("read", ()), *previous.get("write", ())]}
        checked_files = {name for check in criteria.values() for name in check["files"]}
        if previous or any(requested.values()) or checked_files:
            item["resources"] = combine_resources(state["workspace"], previous, requested, checked_files)
        planned[item["id"]] = item
        named[name] = item["id"]

    allowed = {t["id"] for t in tasks if t["status"] == "done" or (live and t.get("assignment", 1) == assignment)}
    allowed.update(planned)
    for job in jobs:
        item = planned[named[job["worker"]]]
        deps = [named.get(ref[1:]) if ref.startswith("@") else ref for ref in job["inputs"]]
        if not set(deps).issubset(allowed) or len(set(deps)) != len(deps):
            raise WorkflowError("An input must identify a task or a named worker in this assignment")
        item["inputs"] = list(dict.fromkeys([*item["inputs"], *deps]))
        old = by_id.get(item["id"])
        if old and item != old:
            item["revision"] = old.get("revision", 0) + 1

    updated_sources = replacements(t for t in planned.values() if t["id"] not in by_id)
    if updated_sources:
        for item in {**by_id, **planned}.values():
            if item["status"] in ("done", "cancelled"):
                continue
            inputs = list(dict.fromkeys(ref if ref == item.get("supersedes") else updated_sources.get(ref, ref)
                                        for ref in item["inputs"]))
            if inputs != item["inputs"]:
                updated = dict(item, inputs=inputs)
                if item["id"] in by_id:
                    updated["revision"] = by_id[item["id"]].get("revision", 0) + 1
                planned[item["id"]] = updated

    check_plan_dependencies(state, planned)
    return {tid: task for tid, task in planned.items() if task != by_id.get(tid)}


def restore_recheck_inputs(tasks):
    """Older drivers could leave a pending recheck waiting for a cancelled replacement."""
    cancelled = {t["id"]: t["supersedes"] for t in tasks if t["status"] == "cancelled" and t.get("supersedes")}
    if not cancelled:
        return
    newer = replacements(tasks)
    for task in tasks:
        if task["status"] != "ready" or not task.get("supersedes"):
            continue
        if any(ref in cancelled for ref in task["inputs"]):
            sources = (current_source(cancelled[ref], newer) if ref in cancelled else ref for ref in task["inputs"])
            task["inputs"] = list(dict.fromkeys(sources))


def peer_target(state, task, worker):
    """Use the peer's latest non-cancelled task, including work from earlier assignments."""
    for target in reversed(state["tasks"]):
        if target["worker"] == worker and target["status"] != "cancelled":
            check_plan_dependencies(state, {task["id"]: task}, peer_edge=(task["id"], target["id"]))
            return target["id"]
    raise WorkflowError(f"{worker} has no active or completed task for a peer reply.")


def delivery_input(state, task, worker):
    """Resolve a mid-task dependency before changing the requester's persisted inputs."""
    source = find_task(state, "@" + worker, current=True)
    if source is None or source["worker"] == task["worker"]:
        raise WorkflowError("Choose a different worker with a task in this assignment.")
    tid = source["id"]
    if tid in task["inputs"]:
        raise WorkflowError(f"The delivery from {tid} is already in this worker's inputs.")
    check_plan_dependencies(state, {task["id"]: dict(task, inputs=[*task["inputs"], tid])})
    return tid


def plan_notices(state, assignment, task, outgoing):
    """Resolve all recipients before committing any part of the worker's reply."""
    if not outgoing:
        return []
    previous = state.get("worker_notices", [])
    revision = task.get("revision", 0)
    seen = {(n["recipient"], n["text"]) for n in previous
            if n["assignment"] == assignment and n["source_task"] == task["id"] and n["source_revision"] == revision}
    planned = []
    for notice in outgoing:
        recipient, text = notice["recipient"].strip(), notice["text"].strip()
        if recipient == task["worker"] or recipient not in state["workers"]:
            raise WorkflowError(f"Cannot send a notice to {recipient!r}. Choose another named worker on this team.")
        if (recipient, text) in seen:
            continue
        seen.add((recipient, text))
        planned.append(dict(id=f"N{len(previous) + len(planned) + 1}", assignment=assignment,
                            sender=task["worker"], source_task=task["id"], source_revision=revision,
                            recipient=recipient, text=text, received=False))
    return planned


def commit_jobs(state, planned):
    existing = {t["id"]: t for t in state["tasks"]}
    for tid, task in planned.items():
        state["workers"].setdefault(task["worker"], {"thread": None})
        if tid in existing:
            existing[tid].update(task)
        else:
            state["tasks"].append(task)


def find_task(state, selector, current=False):
    tasks = state["tasks"]
    if current:
        tasks = [t for t in tasks if t.get("assignment", 1) == len(state["goals"])]
    by_id = next((t for t in tasks if t["id"] == selector), None)
    if by_id:
        return by_id
    name = selector.removeprefix("@")
    return next((t for t in reversed(tasks) if t["worker"] == name), None)
