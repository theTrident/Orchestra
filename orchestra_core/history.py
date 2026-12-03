"""Compact lead context and exact, read-only lookups into a run's own history."""
from .store import WorkflowError


# Keep older records identifiable without repeatedly copying full deliveries.
PREVIEW_LENGTH = 320


def preview(text):
    return text if len(text) <= PREVIEW_LENGTH else text[:PREVIEW_LENGTH].rstrip() + "…"


def conclusions(state):
    assignment = 1
    results = {}
    for event in state.get("events", []):
        if event["kind"] == "followup":
            assignment += 1
        elif event["kind"] == "finish":
            results[assignment] = event["text"]
    if state.get("result"):
        results[len(state["goals"])] = state["result"]
    return results


def lead_history(state):
    goals = state["goals"]
    current = len(goals)
    tasks = []
    for task in state["tasks"]:
        if task["status"] != "done":
            continue
        assignment = task.get("assignment", 1)
        delivery = task["result"]
        entry = dict(id=task["id"], assignment=assignment, worker=task["worker"],
                     instruction=task["instruction"], result=delivery, supersedes=task.get("supersedes"))
        if assignment < current:
            entry["instruction"] = preview(entry["instruction"])
            entry["result"] = dict(outcome=delivery.get("outcome"), summary=preview(delivery["summary"]))
        tasks.append(entry)
    earlier = [{"goal": preview(goals[number-1]), "result": preview(result)}
               for number, result in conclusions(state).items() if number < current]
    return dict(goals=[*(preview(goal) for goal in goals[:-1]), goals[-1]], previous_results=earlier, tasks=tasks)


def recall(state, references):
    """Resolve only references in this run. Keep the stored text and its provenance."""
    tasks = {t["id"]: t for t in state["tasks"] if t["status"] == "done"}
    assignments = {f"A{n}": (state["goals"][n-1], text) for n, text in conclusions(state).items()}
    questions = {q["id"]: q for q in state.get("questions", [])}
    result = {}
    for ref in references:
        if ref in result:
            raise WorkflowError(f"Duplicate evidence reference: {ref}")
        if ref in tasks:
            result[ref] = tasks[ref]
        elif ref in questions:
            result[ref] = questions[ref]
        elif ref in assignments:
            goal, text = assignments[ref]
            result[ref] = dict(goal=goal, conclusion=text)
        else:
            raise WorkflowError(f"Unknown delivery, assignment or question: {ref}")
    return result
