"""Render a portable, read-only handoff from one saved workflow snapshot."""
from collections import defaultdict
from textwrap import indent

from .history import conclusions
from .share import portable_text
from .watch import plain, task_status


def _field(rows, label, value):
    """Keep operator and model text literal, including multiline evidence."""
    if not value:
        return
    text = plain(value)
    if any(ch in text for ch in "\\`*_[]<>&~\n"):
        rows.extend((label, "", indent(text, "    "), ""))
    else:
        rows.extend((f"- {label} — {text}", ""))


def _delivery(rows, label, result):
    if result:
        _field(rows, label, result["summary"])
        for evidence in result.get("evidence", []):
            _field(rows, "Evidence", evidence)


def handoff_report(state):
    """Return Markdown without starting sessions or reading the workspace."""
    goals = state["goals"]
    rows = ["# Workflow handoff", "",
            f"Provider {state['backend']} | Status {state['phase']}", ""]
    if state.get("worker_backends"):
        _field(rows, "Worker providers", ", ".join(f"{name}={provider}" for name, provider in state["worker_backends"].items()))
    _field(rows, "Workspace", ".")
    _field(rows, "Run error", state.get("error"))
    for question in sorted(state["questions"], key=lambda q: bool(q.get("answer") or q.get("superseded"))):
        status = "Open"
        if question.get("answer"):
            status = "Answered"
        elif question.get("superseded"):
            status = "Superseded"
        _field(rows, f"{status} decision {question['id']}", question["text"])
        if status == "Open":
            for number, option in enumerate(question.get("options", []), 1):
                _field(rows, f"Option {number}", option)
            _field(rows, "Recommendation", question.get("recommendation"))
        _field(rows, "Answer", question.get("answer"))
        scope = "Project preference (all backends)" if question.get("remember_scope") == "project" else "Remembered preference"
        _field(rows, scope, question.get("remember"))
    for number, queued in enumerate(state.get("queued_tasks", []), 1):
        _field(rows, f"Queued assignment {number}", queued)

    # Old snapshots store past conclusions in finish events and scope tasks to
    # assignment 1 when their assignment number is absent.
    results = conclusions(state)
    notices = defaultdict(list)
    assignment = 1
    for event in state.get("events", []):
        if event["kind"] == "followup":
            assignment += 1
        elif event["kind"] == "permission":
            notices[assignment].append(event["text"])
    tasks = defaultdict(list)
    replacements = {}
    for task in state.get("tasks", []):
        tasks[task.get("assignment", 1)].append(task)
        if task.get("supersedes"):
            replacements[task["supersedes"]] = task["id"]
    exchanges = defaultdict(list)
    for exchange in state.get("peer_requests", []):
        exchanges[exchange["requester"]].append(exchange)
    for number in range(len(goals), 0, -1):
        rows.extend((f"## Assignment {number}", ""))
        _field(rows, "Goal", goals[number - 1])
        _field(rows, "Lead conclusion", results.get(number))
        for notice in notices[number]:
            _field(rows, "Permission notice", notice)
        for note in state.get("operator_messages", []):
            if note.get("assignment", 1) == number:
                status = "reviewed" if note.get("reviewed") else "awaiting review"
                _field(rows, f"Operator update {note['id']} ({status})", note["text"])
        for task in tasks[number]:
            tid = task["id"]
            result = task.get("result")
            status = task_status(state, task)
            rows.extend((f"### {tid} · {task['worker']} · {status}", ""))
            if tid in replacements:
                rows.extend((f"Superseded by {replacements[tid]}", ""))
            if task.get("supersedes"):
                rows.extend((f"Replaces {task['supersedes']}", ""))
            if task.get("revision"):
                rows.extend((f"Plan revision {task['revision']}", ""))
            if task.get("inputs"):
                rows.extend(("Inputs: " + ", ".join(task["inputs"]), ""))
            _field(rows, "Assignment", task["instruction"])
            for access, names in task.get("resources", {}).items():
                _field(rows, f"Resource {access}", ", ".join(names))
            for criterion in task.get("acceptance", []):
                label = criterion["criterion"]
                owner = task.get("output_verifiers", {}).get(label)
                _field(rows, f"Required check (verified by {owner})" if owner else "Required check", label)
            for check in task.get("verification", []):
                _field(rows, f"Check ({check['outcome']})", f"{check['criterion']} — {check['observation']}")
                _field(rows, "Checked commit", check.get("commit"))
                if check.get("unstable"):
                    _field(rows, "Check scope", "Inputs changed during this turn.")
            for constraint in task.get("constraints", []):
                _field(rows, "Constraint", constraint)
            _field(rows, "Worker error", task.get("error"))
            _delivery(rows, "Last checkpoint", task.get("checkpoint"))
            label = "Delivery (needs input)" if result and result.get("outcome") == "needs_input" else "Delivery"
            _delivery(rows, label, result)
            for request in exchanges[tid]:
                label = (f"Peer request {request['id']} to {request['worker']} "
                         f"({request['target_task']}, {request['status']})")
                _field(rows, label, request["question"])
                for evidence in request.get("evidence", []):
                    _field(rows, "Evidence sent", evidence)
                _delivery(rows, "Peer reply", request.get("result"))
                _field(rows, "Peer error", request.get("error"))
    return portable_text("\n".join(rows).rstrip("\n"), state)
