"""Compact turn context and exact, read-only lookups into a run's own history."""
import json
from collections import defaultdict

from .store import WorkflowError


# Keep older records identifiable without repeatedly copying full deliveries.
PREVIEW_LENGTH = 320
HISTORY_BYTES = 32 * 1024
INPUT_EVIDENCE_BYTES = 16 * 1024


def preview(text):
    return text if len(text) <= PREVIEW_LENGTH else text[:PREVIEW_LENGTH].rstrip() + "…"


def decisions(state, *, compact_before=0, required=()):
    """Keep every operator answer. Only omit redundant choices from old decisions."""
    records = []
    for question in state["questions"]:
        if not question.get("answer") or question.get("kind") == "rework":
            continue
        row = dict(id=question["id"], question=question["text"], answer=question["answer"])
        options = question.get("options", [])
        if (question.get("assignment", compact_before) >= compact_before
                or row["id"] in required or row["answer"] not in options):
            row["options"] = options
        records.append(row)
    return records


def worker_history(state, sources):
    """Keep the original brief and the goals of the worker's task and direct inputs."""
    goals = state["goals"]
    current = len(goals)
    needed = {1, *(t.get("assignment", 1) for t in sources)}
    required = {qid for task in sources for key in ("acceptance", "verification")
                for check in task.get(key, []) for qid in check["decisions"]}
    history = dict(goals=goals[-2:], decisions=decisions(state, compact_before=current, required=required))
    if current > 2:
        history["current_assignment"] = current
        history["earlier_goals"] = {f"A{n}": goals[n-1] for n in sorted(needed) if n < current-1}
    return history


def defer_evidence(context, requested):
    """Omit only large evidence arrays from the worker's private input copies."""
    available = {}
    for entry in context["inputs"]:
        delivery = entry["result"]
        if entry["id"] in requested or delivery.get("outcome") != "done":
            continue
        evidence = delivery.get("evidence", [])
        if len(json.dumps(evidence, ensure_ascii=False).encode("utf-8")) <= INPUT_EVIDENCE_BYTES:
            continue
        available[entry["id"]] = len(evidence)
        entry["result"] = {key: value for key, value in delivery.items() if key != "evidence"}
    if available:
        context["available_evidence"] = available
    return tuple(available)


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
