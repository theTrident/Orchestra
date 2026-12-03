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
            if item["status"] == "done":
                continue
            inputs = list(dict.fromkeys(ref if ref == item.get("supersedes") else updated_sources.get(ref, ref)
                                        for ref in item["inputs"]))
            if inputs != item["inputs"]:
                updated = dict(item, inputs=inputs)
                if item["id"] in by_id:
                    updated["revision"] = by_id[item["id"]].get("revision", 0) + 1
                planned[item["id"]] = updated

    graph = {tid: t.get("inputs", []) for tid, t in {**by_id, **planned}.items()}
    check_dependencies(graph)
    return {tid: task for tid, task in planned.items() if task != by_id.get(tid)}


def delivery_input(state, task, worker):
    """Resolve a mid-task dependency before changing the requester's persisted inputs."""
    source = find_task(state, "@" + worker, current=True)
    if source is None or source["worker"] == task["worker"]:
        raise WorkflowError("Choose a different worker with a task in this assignment.")
    tid = source["id"]
    if tid in task["inputs"]:
        raise WorkflowError(f"The delivery from {tid} is already in this worker's inputs.")
    graph = {t["id"]: t["inputs"] for t in state["tasks"]}
    graph[task["id"]] = [*task["inputs"], tid]
    check_dependencies(graph)
    return tid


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
