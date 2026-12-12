"""Compact lead context and exact, read-only lookups into a run's own history."""
import json
from collections import defaultdict

from .store import WorkflowError


# Keep older records identifiable without repeatedly copying full deliveries.
PREVIEW_LENGTH = 320
HISTORY_BYTES = 32 * 1024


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
    earlier = [{"id": f"A{number}", "result": preview(result)}
               for number, result in conclusions(state).items() if number < current]
    return dict(goals=[*(preview(goal) for goal in goals[:-1]), goals[-1]], previous_results=earlier, tasks=tasks)


def prompt_history(context):
    """Send a contiguous suffix of complete assignment previews to the lead."""
    goals, tasks = context["goals"], context["tasks"]
    current = len(goals)
    results = {int(item["id"][1:]): item for item in context["previous_results"]}
    older = defaultdict(list)
    for task in tasks:
        if task["assignment"] < current:
            older[task["assignment"]].append(task)

    # Charge the UTF-8 JSON size, including escaped text. Reserve brackets for
    # the three arrays. Current work and explicitly recalled evidence stay intact.
    remaining = HISTORY_BYTES - 6
    first = current
    for n in range(current - 1, 0, -1):
        group = [goals[n-1], *older.get(n, ())]
        if n in results:
            group.append(results[n])
        remaining -= len(json.dumps(group, ensure_ascii=False).encode("utf-8"))
        if remaining < 0:
            break
        first = n
    return dict(current_assignment=current, goals=goals[first-1:],
                tasks=[t for t in tasks if t["assignment"] >= first],
                previous_results=[item for n, item in results.items() if n >= first])


def recall(state, references):
    """Resolve only references in this run. Keep the stored text and its provenance."""
    tasks = {t["id"]: t for t in state["tasks"] if t["status"] == "done"}
    # A past assignment can have deliveries even if its finish event is missing.
    goals, results = state["goals"], conclusions(state)
    assignments = {f"A{n}": (goal, results.get(n)) for n, goal in enumerate(goals, 1)
                   if n < len(goals) or n in results}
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
