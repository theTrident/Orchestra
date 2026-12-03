"""Read-only worker inspection in a dedicated tmux window or a regular terminal."""
import json
import os
import re
import select
import shutil
import subprocess
import sys
import termios
import time
import tty
from pathlib import Path

from .coordination import find_task
from .evidence import review_issues
from .history import recall
from .store import WorkflowError


def task_status(state, task):
    if task["status"] == "ready":
        done = {t["id"] for t in state["tasks"] if t["status"] == "done"}
        pending = [tid for tid in task["inputs"] if tid not in done]
        if pending:
            return "waiting for " + ", ".join(pending)
    if task["status"] == "waiting_peer":
        request = next((r for r in state.get("peer_requests", []) if r["requester"] == task["id"] and r["status"] != "done"), None)
        if request:
            return f"waiting for {request['worker']} to answer {request['id']}"
    return task["status"]


def worker_view(state, selector="", *, checkpoints=False):
    if not selector:
        rows = []
        for name in state["workers"]:
            task = find_task(state, "@" + name, current=True)
            rows.append(f"{name}  {task['id']}  {task_status(state, task)}" if task else f"{name}  idle")
            if checkpoints and task and task["status"] != "done" and task.get("checkpoint"):
                rows.append("  Last update  " + task["checkpoint"]["summary"])
        if not rows and state.get("team_size") == 0:
            return "Solo mode. The lead owns this assignment."
        return "\n".join(rows) or "The lead has not assigned workers yet."
    t = find_task(state, selector)
    if t is None:
        return f"Unknown worker or task {selector}. Use /workers to list the team."
    lines = [f"{t['id']}  {t['worker']}  {task_status(state, t)}", t["instruction"]]
    if t["inputs"]:
        lines.append("Inputs  " + ", ".join(t["inputs"]))
    for access, names in t.get("resources", {}).items():
        if names:
            lines.append(f"Resource {access}  " + ", ".join(names))
    for check in t.get("verification", []):
        lines.append(f"{check['criterion']}  {check['outcome']}  {check['observation']}")
    lines.extend("Constraint  " + text for text in t.get("constraints", []))
    for label, result in (("Checkpoint", t.get("checkpoint")), ("Delivery", t.get("result"))):
        if result:
            lines.append(label + "  " + result["summary"])
            lines.extend("  " + item for item in result.get("evidence", []))
    for msg in state.get("peer_requests", []):
        if msg["requester"] == t["id"] or msg.get("target_task") == t["id"]:
            lines.append(f"{msg['id']}  {msg['source']} -> {msg['worker']}  {msg['question']}")
            if msg.get("result"):
                lines.append("  Reply  " + msg["result"]["summary"])
                lines.extend("    " + value for value in msg["result"]["evidence"])
    if t.get("error"):
        lines.append("Error  " + t["error"])
    return "\n".join(lines)


def evidence_view(state, references, check=False):
    if not references:
        raise WorkflowError("Choose a saved record, for example T1, A1 or Q1.")
    records = recall(state, references)
    if check:
        if any(not ref.startswith("T") for ref in references):
            raise WorkflowError("Use --check with delivery IDs such as T1.")
        records = {"records": records, "review_issues": review_issues(state, references)}
    return json.dumps(records, ensure_ascii=False, indent=2)


def inspection(store, run_id, text, active):
    command, _, arg = text.partition(" ")
    if command == "/help":
        return ("Type a message to the lead while it works. /next TASK queues work. /after WORKER SOURCE adds a dependency. "
                "/workers lists the team. /worker NAME opens its view. /status shows progress. /report shows the handoff. "
                "/evidence T1 reads the full delivery. "
                "/lead TEXT adds context at a decision. /remember RULE and /remember-project RULE save a preference with an answer.")
    if active and command == "/quit":
        return "Detach tmux to leave the team running. Ctrl-C interrupts the current turn."
    if command not in ("/workers", "/worker", "/status", "/report", "/evidence"):
        return None
    state = store.read(run_id)
    if command == "/evidence":
        args = arg.split()
        return evidence_view(state, [word for word in args if word != "--check"], "--check" in args)
    if command == "/report":
        from .handoff import handoff_report
        return handoff_report(state)
    if command == "/worker":
        if not arg.strip():
            raise WorkflowError("Use /worker NAME or /worker T1.")
        return open_worker(store, state, arg.strip())
    roster = worker_view(state, checkpoints=command == "/status")
    if command == "/status":
        return f"Task {len(state['goals'])}  {state['phase']}  |  {len(state.get('queued_tasks', []))} queued\n" + roster
    return roster


def worker_name(state, selector):
    task = find_task(state, selector)
    if task:
        return task["worker"]
    raise WorkflowError(f"Unknown worker or task {selector}. Use /workers to list the team.")


def plain(text):
    text = re.sub(r"\x1b\[[0-?]*[ -/]*[@-~]", "", text)
    return "".join(ch for ch in text if ch.isprintable() or ch in "\n\t")


def event_line(event):
    text = event["text"]
    if event["kind"] == "subagent":
        detail = event.get("detail") or {}
        text = "  ".join(filter(None, [detail.get("tool"), detail.get("status"),
                                      ", ".join(detail.get("receiver_thread_ids") or [])])) or text
    return plain(f"{event['at'][11:19]}  {event['kind']}  {text}")


def open_worker(store, state, selector):
    name = worker_name(state, selector)
    pane = os.environ.get("TMUX_PANE")
    if not (pane and os.environ.get("TMUX") and shutil.which("tmux")):
        return worker_view(state, selector) + f"\nLive view in another terminal: orchestra worker {name} --run {state['id']} --watch"

    def tmux(*args):
        try:
            result = subprocess.run(["tmux", *args], text=True, capture_output=True, timeout=6)
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise WorkflowError(f"Cannot open the tmux worker view: {exc}") from exc
        if result.returncode:
            raise WorkflowError("Cannot open the tmux worker view: " + result.stderr.strip())
        return result.stdout.strip()

    session = tmux("display-message", "-p", "-t", pane, "#{session_id}")
    marker = f"{state['id']}/{name}"
    window_format = "#{window_id} #{?@orchestra_worker,#{@orchestra_worker},#{@codex_work_worker}}"
    for row in tmux("list-windows", "-t", session, "-F", window_format).splitlines():
        window, _, value = row.partition(" ")
        if value == marker:
            tmux("select-window", "-t", session + ":" + window)
            return f"Opened the existing view for {name}."
    launcher = str(Path(__file__).resolve().parents[1] / "orchestra")
    # An observer only needs this snapshot, including runs in a legacy or provider-specific directory.
    run_root = store.directory(state["id"]).parent
    window = tmux("new-window", "-d", "-P", "-F", "#{window_id}", "-t", session + ":", "-n", "worker-" + name,
                  "-c", state["workspace"], "env", "ORCHESTRA_HOME=" + str(run_root), sys.executable, "-B",
                  launcher, "worker", name, "--run", state["id"], "--watch")
    tmux("set-option", "-w", "-t", window, "@orchestra_worker", marker)
    tmux("select-window", "-t", session + ":" + window)
    return f"Opened the live view for {name}."


def inspect_worker(store, run_id, selector, watch=False):
    state = store.read(run_id)
    name = worker_name(state, selector)
    print(f"Worker {name}  |  Run {run_id}", flush=True)
    if watch:
        print("Live view. Press q to close. Use tmux last-window to return to the lead.", flush=True)
    print(plain(worker_view(state, selector)), flush=True)
    history = [e for e in state["events"] if e.get("actor") == name and e["kind"] in ("thread", "subagent", "permission")]
    for event in history[-6:]:
        print(event_line(event), flush=True)
    path = store.trace_path(run_id, name)
    position, seen = 0, len(state["events"])
    snapshot = store.directory(run_id) / "state.json"
    stamp = None

    def traces(initial=False):
        nonlocal position
        if not path.is_file():
            return
        with path.open(encoding="utf-8") as stream:
            stream.seek(position)
            rows = []
            while line := stream.readline():
                if not line.endswith("\n"):
                    break
                position = stream.tell()
                try:
                    item = json.loads(line)
                except ValueError:
                    continue
                rows.append(f"{item['at'][11:19]}  {item['task']}  {plain(item['text'])}")
            for row in rows[-8:] if initial else rows:
                print(row, flush=True)

    traces(initial=True)
    if not watch:
        return
    fd = sys.stdin.fileno() if sys.stdin.isatty() else None
    settings = termios.tcgetattr(fd) if fd is not None else None
    if settings:
        tty.setcbreak(fd, termios.TCSANOW)
    try:
        while True:
            if fd is not None:
                if select.select([fd], [], [], 0.3)[0] and os.read(fd, 1) in (b"", b"q", b"Q", b"\x04"):
                    return
            else:
                if state["phase"] in ("done", "waiting") or state.get("error"):
                    return
                time.sleep(0.3)
            traces()
            stat = snapshot.stat()
            current = (stat.st_ino, stat.st_mtime_ns)
            if current == stamp:
                continue
            stamp = current
            state = store.read(run_id)
            for event in state["events"][seen:]:
                task_id = event.get("task")
                if name not in (event.get("actor"), event.get("recipient")):
                    if not any(t["worker"] == name and t["id"] in event.get("affected", []) for t in state["tasks"]):
                        continue
                if event["kind"] == "delivered":
                    task = next(t for t in state["tasks"] if t["id"] == task_id)
                    delivery = task["result"]
                    print(plain("Delivery  " + delivery["summary"]), flush=True)
                    for evidence in delivery["evidence"]:
                        print(plain("  " + evidence), flush=True)
                else:
                    print(event_line(event), flush=True)
                    for evidence in event.get("evidence", []):
                        print(plain("  " + evidence), flush=True)
            seen = len(state["events"])
    finally:
        if settings:
            termios.tcsetattr(fd, termios.TCSANOW, settings)
