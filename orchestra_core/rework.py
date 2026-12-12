"""Recognize repeated dispatches from completed work in the current operator decision window."""

MAX_AUTOMATIC_BATCHES = 5


def _signature(task, tasks):
    instructions = [task["instruction"], *task.get("constraints", [])]
    # Preserve case, quoted literals, and multiline code in a worker instruction.
    instructions = tuple(text.strip() if any(c in text for c in "\n'\"`") else " ".join(text.split())
                         for text in instructions)
    inputs = tuple(sorted(ref for ref in task.get("inputs", []) if ref != task.get("supersedes")))
    access = task.get("resources", {})
    checks = tuple(sorted((c["criterion"], tuple(sorted(c["files"])), tuple(sorted(c["decisions"])))
                          for c in task.get("acceptance", [])))
    verifiers = tuple(sorted((label, tasks.get(tid, {}).get("worker", tid))
                             for label, tid in task.get("output_verifiers", {}).items()))
    scope = (inputs, tuple(sorted(access.get("read", []))), tuple(sorted(access.get("write", []))), checks, verifiers)
    return instructions, scope


def rework_reason(state, planned, outstanding=False):
    """Explain why another proposed dispatch needs operator approval, or return None."""
    assignment = len(state["goals"])
    tasks = {t["id"]: t for t in state["tasks"]}
    new = [t for tid, t in planned.items() if tid not in tasks]
    if not new:
        return None
    completed = {tid for tid, t in tasks.items() if t["status"] == "done" and t.get("assignment", 1) == assignment}
    batches = []
    for event in reversed(state.get("events", [])):
        kind = event["kind"]
        if kind == "followup" or (kind == "decision" and not event.get("rework_approved")):
            break
        if kind in ("delegate", "decision", "adjusted") and event.get("affected"):
            batches.append(event)

    # A live adjustment can add a task and revise existing tasks in the same event.
    # Count each task only in the batch that first dispatched it.
    dispatched = set()
    last_round = None
    rounds = 0
    for event in reversed(batches):
        ids = [tid for tid in event["affected"] if tid not in dispatched]
        dispatched.update(ids)
        if ids and completed.issuperset(ids):
            rounds += 1
            last_round = (ids, event.get("evidence_repair", False))
    history = completed & dispatched
    if not history:
        return None

    tasks.update(planned)
    prior = {}
    for tid, t in tasks.items():
        if tid in history:
            prior.setdefault(_signature(t, tasks), {})[t["worker"]] = tid
    for task in new:
        previous = task.get("supersedes")
        if previous:
            while previous in tasks:
                parent = tasks[previous].get("supersedes")
                if not parent:
                    break
                if previous in history:
                    return f"{task['worker']} already completed recheck {previous}. This dispatch would recheck the same work again."
                previous = parent
        else:
            signature = _signature(task, tasks)
            matches = prior.get(signature, {})
            identical = matches.get(task["worker"])
            if not identical and matches and any(signature[1]):
                identical = next(reversed(matches.values()))
            if identical:
                return f"The proposed job for {task['worker']} repeats the instructions and scope of completed {identical}."
    if outstanding and last_round and last_round[1]:
        return "Required checks are still unresolved after the previous repair dispatch (" + ", ".join(last_round[0]) + ")."
    if rounds >= MAX_AUTOMATIC_BATCHES:
        return f"{rounds} worker batches have completed. Continuing this assignment requires another operator decision."
    return None
