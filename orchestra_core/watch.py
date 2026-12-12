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
from datetime import datetime, timezone
from pathlib import Path

from .command_logs import view_logs
from .coordination import find_task
from .evidence import review_issues
from .history import recall
from .store import WorkflowError
from .usage import usage_text


def task_status(state, task, *, elapsed=False):
    wait = state.get("dispatch_waits", {}).get(task["id"])
    if wait and task["status"] == "ready" and not state.get("error"):
        if elapsed:
            seconds = max(0, int((datetime.now(timezone.utc) - datetime.fromisoformat(wait["since"])).total_seconds()))
            return f"{wait['reason']} ({seconds // 60:02d}:{seconds % 60:02d})"
        return wait["reason"]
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


def status_attention(state):
    """Operator actions recorded in this snapshot. Ordinary scheduler waits stay in the roster."""
    lines = []
    if state["lead"]["status"] == "error":
        lines.append("Lead turn failed. Inspect the run error before resuming.")
    for item in (*state["tasks"], *state.get("peer_requests", [])):
        if item["status"] == "error":
            task_id = item.get("target_task", item["id"])
            lines.append(f"{item['id']} ({item['worker']}) failed. Inspect /worker {task_id} before retrying.")
    if state.get("error") and not lines:
        lines.append("Inspect the run error before resuming.")
    if state["phase"] == "waiting":
        question = state["questions"][-1]
        lines.extend(question_lines(question, prefix="Answer "))
    if state.get("acceptance_status") == "incomplete" and state["phase"] == "done":
        lines.append("Review the handoff for this incomplete assignment.")
    return lines


def question_lines(question, *, prefix=""):
    yield f"{prefix}{question['id']}  {plain(question['text'])}"
    for number, option in enumerate(question["options"], 1):
        yield f"  {number}. {plain(option)}"
    if question["recommendation"]:
        yield "Recommendation   " + plain(question["recommendation"])


def _notices(state, task, *, pinned, initial=False):
    notices = state.get("worker_notices", [])
    if not notices:
        return
    name = task["worker"]
    # Unread notices belong to the worker's current assignment, even before its first task.
    show_pending = not pinned or find_task(state, "@" + name, current=True) is task
    for notice in notices:
        pending = (show_pending and not notice["received"] and notice["recipient"] == name
                   and notice["assignment"] == len(state["goals"]))
        if pinned or initial:
            involved = task["id"] in (notice["source_task"], notice.get("received_task"))
        else:
            involved = notice["sender"] == name or (notice["received"] and notice["recipient"] == name)
        if pending or involved:
            yield notice


def _notice_line(notice):
    status = "received in " + notice["received_task"] if notice["received"] else "unread"
    return (f"Notice {notice['id']}  {notice['sender']} ({notice['source_task']}) -> {notice['recipient']}"
            f"  [{status}]  {notice['text']}")


def _delivery_label(task_id, selector):
    return "Delivery" if selector == task_id else f"Delivery {task_id}"


def worker_view(state, selector="", *, checkpoints=False):
    if not selector:
        rows = []
        for name in state["workers"]:
            task = find_task(state, "@" + name, current=True)
            rows.append(f"{name}  {task['id']}  {task_status(state, task, elapsed=True)}" if task else f"{name}  idle")
            if checkpoints and task and task["status"] != "done" and task.get("checkpoint"):
                rows.append("  Last update  " + task["checkpoint"]["summary"])
        if not rows and state.get("team_size") == 0:
            return "Solo mode. The lead owns this assignment."
        return "\n".join(rows) or "The lead has not assigned workers yet."
    t = find_task(state, selector)
    if t is None:
        return f"Unknown worker or task {selector}. Use /workers to list the team."
    lines = [f"{t['id']}  {t['worker']}  {task_status(state, t, elapsed=True)}", t["instruction"]]
    if t["inputs"]:
        lines.append("Inputs  " + ", ".join(t["inputs"]))
    for access, names in t.get("resources", {}).items():
        if names:
            lines.append(f"Resource {access}  " + ", ".join(names))
    for check in t.get("verification", []):
        lines.append(f"{check['criterion']}  {check['outcome']}  {check['observation']}")
    lines.extend("Constraint  " + text for text in t.get("constraints", []))
    for label, result in (("Checkpoint", t.get("checkpoint")), (_delivery_label(t["id"], selector), t.get("result"))):
        if result:
            lines.append(label + "  " + result["summary"])
            lines.extend("  " + item for item in result.get("evidence", []))
    for msg in state.get("peer_requests", []):
        if msg["requester"] == t["id"] or msg.get("target_task") == t["id"]:
            lines.append(f"{msg['id']}  {msg['source']} -> {msg['worker']}  {msg['question']}")
            if msg.get("error"):
                lines.append("  Error  " + msg["error"])
            if msg.get("result"):
                lines.append("  Reply  " + msg["result"]["summary"])
                lines.extend("    " + value for value in msg["result"]["evidence"])
    lines.extend(_notice_line(n) for n in _notices(state, t, pinned=t["id"] == selector, initial=True))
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


def task_logs(store, run_id, task_id, log_id=None):
    state = store.read(run_id)
    if not any(task["id"] == task_id for task in state["tasks"]):
        raise WorkflowError("Choose a task ID from this run, for example T1.")
    if not state.get("keep_command_logs"):
        raise WorkflowError("Command log capture is off for this run. Start a run with --keep-command-logs to save long worker output.")
    return plain(view_logs(store.directory(run_id), task_id, log_id))


def inspection(store, run_id, text, active, inline=None):
    command, _, arg = text.partition(" ")
    if command == "/help":
        return ("Type a message to the lead while it works. /next TASK queues work. /after WORKER SOURCE adds a dependency. "
                "/workers lists the team. /worker NAME opens its view. /status shows progress. /report shows the handoff. "
                "/usage shows provider counts. /evidence T1 reads the full delivery. /logs T1 lists saved command output. "
                "/lead TEXT adds context at a decision. /remember RULE and /remember-project RULE save a preference with an answer.")
    if active and command == "/quit":
        return "Detach tmux to leave the team running. Ctrl-C interrupts the current turn."
    if command == "/logs":
        parts = arg.split()
        if len(parts) not in (1, 2):
            raise WorkflowError("Use /logs TASK [LOG_ID], for example /logs T1.")
        return task_logs(store, run_id, *parts)
    if command not in ("/workers", "/worker", "/status", "/usage", "/report", "/evidence"):
        return None
    state = store.read(run_id)
    if command == "/usage":
        return usage_text(state)
    if command == "/evidence":
        args = arg.split()
        return evidence_view(state, [word for word in args if word != "--check"], "--check" in args)
    if command == "/report":
        from .handoff import handoff_report
        return handoff_report(state)
    if command == "/worker":
        if not arg.strip():
            raise WorkflowError("Use /worker NAME or /worker T1.")
        return open_worker(store, state, arg.strip(), inline)
    roster = worker_view(state, checkpoints=command == "/status")
    if command == "/status":
        rows = [f"Task {len(state['goals'])}  {state['phase']}  |  {len(state.get('queued_tasks', []))} queued"]
        attention = status_attention(state)
        if attention:
            rows.extend(["Needs attention", *attention, "Workers"])
        return "\n".join([*rows, roster])
    return roster


def worker_target(state, selector):
    task = find_task(state, selector)
    if task:
        return task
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


def open_worker(store, state, selector, inline=None):
    target = worker_target(state, selector)
    name = target["worker"]
    pinned = target["id"] == selector
    follow = selector if pinned else "@" + name
    pane = os.environ.get("TMUX_PANE")
    interactive = sys.stdin.isatty() and sys.stdout.isatty()
    if not (interactive and pane and os.environ.get("TMUX") and shutil.which("tmux")):
        if interactive and inline is not None:
            inline(store, state["id"], follow)
            return ""
        command = f"orchestra worker {follow} --run {state['id']} --watch"
        return worker_view(state, selector) + f"\nLive view in another terminal: {command}"

    def tmux(*args):
        try:
            result = subprocess.run(["tmux", *args], text=True, capture_output=True, timeout=6)
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise WorkflowError(f"Cannot open the tmux worker view: {exc}") from exc
        if result.returncode:
            raise WorkflowError("Cannot open the tmux worker view: " + result.stderr.strip())
        return result.stdout.strip()

    session = tmux("display-message", "-p", "-t", pane, "#{session_id}")
    marker = f"{state['id']}/{name}" + (f"/{selector}" if pinned else "")
    window_format = "#{window_id} #{?@orchestra_worker,#{@orchestra_worker},#{@codex_work_worker}}"
    for row in tmux("list-windows", "-t", session, "-F", window_format).splitlines():
        window, _, value = row.partition(" ")
        if value == marker:
            tmux("select-window", "-t", session + ":" + window)
            return f"Opened the existing view for {selector}."
    launcher = str(Path(__file__).resolve().parents[1] / "orchestra")
    # An observer only needs this snapshot, including runs in a legacy or provider-specific directory.
    run_root = store.directory(state["id"]).parent
    window = tmux("new-window", "-d", "-P", "-F", "#{window_id}", "-t", session + ":", "-n", "worker-" + (selector if pinned else name),
                  "-c", state["workspace"], "env", "ORCHESTRA_HOME=" + str(run_root), sys.executable, "-B",
                  launcher, "worker", follow, "--run", state["id"], "--watch")
    tmux("set-option", "-w", "-t", window, "@orchestra_worker", marker)
    tmux("select-window", "-t", session + ":" + window)
    return f"Opened the live view for {selector}."


def _trace_row(line, task_id):
    try:
        item = json.loads(line)
    except ValueError:
        return None
    if task_id is None or item["task"] == task_id:
        return f"{item['at'][11:19]}  {item['task']}  {item['text']}"
    return None


def _recent_trace(stream, task_id):
    """Read back to eight matching rows and return the byte offset for live updates."""
    offset = stream.seek(0, os.SEEK_END)
    resume = 0
    recent = []
    fragments = []
    while offset and len(recent) < 8:
        size = min(offset, 16 * 1024)
        offset -= size
        stream.seek(offset)
        block = stream.read(size)
        if not resume:
            newline = block.rfind(b"\n")
            if newline < 0:
                continue
            resume = offset + newline + 1
            block = block[:newline]
        if not offset:
            block = b"\n" + block  # The first record also has a left boundary.
        lines = block.split(b"\n")
        fragments.append(lines.pop())
        if not lines:
            continue
        # The rightmost row can span blocks. Its fragments arrived newest first.
        lines.append(b"".join(reversed(fragments)))
        fragments = [lines.pop(0)]
        for line in reversed(lines):
            row = _trace_row(line, task_id)
            if row is not None:
                recent.append(row)
                if len(recent) == 8:
                    break
    recent.reverse()
    return resume, recent


def inspect_worker(store, run_id, selector, watch=False, *, stop=None, stream=None):
    snapshot = store.directory(run_id) / "state.json"

    def snapshot_stamp():
        stat = snapshot.stat()
        return stat.st_ino, stat.st_mtime_ns

    # Sample before reading so a concurrent replacement is visible on the next poll.
    stamp = snapshot_stamp() if watch else None
    state = store.read(run_id)
    target = worker_target(state, selector)
    name = target["worker"]
    pinned = target["id"] == selector
    if not pinned:
        # A later task ID can have the same spelling as this worker's name.
        selector = "@" + name

    def show(text):
        print(plain(text), file=stream, flush=True)

    def related_requests():
        requests = state.get("peer_requests", ())
        if pinned:
            return {m["id"] for m in requests if selector in (m["requester"], m.get("target_task"))}
        return {m["id"] for m in requests if name in (m["source"], m["worker"])}

    def matches(event):
        affected = event.get("affected", ())
        if pinned:
            if selector in (event.get("task"), event.get("source_task")) or selector in affected:
                return True
        elif name in (event.get("actor"), event.get("recipient")):
            return True
        elif affected and any(task["worker"] == name and task["id"] in affected for task in state["tasks"]):
            return True
        request = event.get("request")
        if event["kind"] == "error" and not request:
            request = event.get("task")  # Older peer failures only recorded the request ID here.
        return request in related

    scope = f"Task {selector}" if pinned else "All tasks"
    show(f"Worker {name}  |  {scope}  |  Run {run_id}")
    if watch:
        show("Live view. Press q to close." if sys.stdin.isatty() else "Live view.")
    show(worker_view(state, selector))
    history_kinds = ("thread", "subagent", "permission", "peer_work", "recheck", "error")
    related = related_requests()
    recent = []
    for event in reversed(state["events"]):
        if event["kind"] in history_kinds and matches(event):
            recent.append(event)
            if len(recent) == 6:
                break
    for event in reversed(recent):
        show(event_line(event))
    path = store.trace_path(run_id, name)
    position, seen = 0, len(state["events"])

    def parked():
        return state["phase"] == "waiting" or (state["phase"] == "done" and not state.get("queued_tasks"))

    def wait_reason(task):
        status = task_status(state, task)
        return (task["id"], status) if status != task["status"] else None

    last_wait = wait_reason(target)

    task_id_filter = selector if pinned else None

    def traces(initial=False):
        nonlocal position
        if not path.is_file():
            return
        with path.open("rb") as stream:
            if initial:
                position, rows = _recent_trace(stream, task_id_filter)
                for row in rows:
                    show(row)
                return
            stream.seek(position)
            for line in stream:
                if not line.endswith(b"\n"):
                    break
                position += len(line)
                row = _trace_row(line, task_id_filter)
                if row is not None:
                    show(row)

    traces(initial=True)
    if not watch:
        return
    # The opening snapshot describes one task. A name watch follows subsequent
    # notice changes across tasks without replaying that worker's older notices.
    notice_states = {n["id"]: n["received"] for n in _notices(state, target, pinned=pinned)}
    fd = sys.stdin.fileno() if sys.stdin.isatty() else None

    def should_warn():
        return state["phase"] in ("lead", "workers") and (
            (fd is None and not state.get("error")) or any(
                turn["status"] == "running" and
                (turn.get("target_task", turn["id"]) == selector if pinned else turn["worker"] == name)
                for turn in (*state["tasks"], *state.get("peer_requests", []))
            )
        )

    settings = termios.tcgetattr(fd) if fd is not None else None
    if settings:
        tty.setcbreak(fd, termios.TCSANOW)
    try:
        closing = False
        warn_if_stopped = should_warn()
        stop_reported = False
        while not closing and (stop is None or not stop.is_set()):
            if fd is not None:
                if select.select([fd], [], [], 0.3)[0] and os.read(fd, 1) in (b"", b"q", b"Q", b"\x04"):
                    return
            was_parked = parked()
            active = None
            if not was_parked and (fd is None or (warn_if_stopped and not stop_reported)):
                # Check the driver before reading its final snapshot so normal completion stays quiet.
                active = store.driver_active(snapshot.parent)
            if fd is None:
                closing = was_parked or active is False or (active is None and bool(state.get("error")))
                if not closing:
                    time.sleep(0.3)
            current = snapshot_stamp()
            changed = current != stamp
            if changed:
                state = store.read(run_id)
                stamp = current
                related = related_requests()
                if was_parked and fd is None:
                    # Another terminal may have answered or started a follow-up.
                    closing = parked()
                if active is False:
                    # A resumed driver may have published this snapshot after the first probe.
                    active = store.driver_active(snapshot.parent)
                    if active:
                        closing = False
                    elif snapshot_stamp() != stamp:
                        # The retry already finished. Read its final delivery before closing.
                        closing = False
                        continue
                if stop_reported and any(event["kind"] == "retry" for event in state["events"][seen:]):
                    # A retry can start and stop between two polls.
                    stop_reported = False
                warn_if_stopped = should_warn()
            # The driver appends activity before it publishes a delivery. Drain
            # after observing the snapshot, including on the final poll.
            traces()
            report_stop = active is False and warn_if_stopped and not stop_reported
            if not changed and not report_stop:
                continue
            target = worker_target(state, selector)
            for notice in _notices(state, target, pinned=pinned):
                if notice_states.get(notice["id"]) != notice["received"]:
                    show(_notice_line(notice))
                    notice_states[notice["id"]] = notice["received"]
            wait = wait_reason(target)
            if wait != last_wait:
                show(f"{target['id']}  {task_status(state, target, elapsed=True)}")
            last_wait = wait
            for event in state["events"][seen:]:
                task_id = event.get("task")
                if not matches(event):
                    continue
                if event["kind"] == "delivered":
                    task = next(t for t in state["tasks"] if t["id"] == task_id)
                    delivery = task["result"]
                    show(_delivery_label(task_id, selector) + "  " + delivery["summary"])
                    for evidence in delivery["evidence"]:
                        show("  " + evidence)
                else:
                    show(event_line(event))
                    for evidence in event.get("evidence", []):
                        show("  " + evidence)
            seen = len(state["events"])
            if report_stop:
                show(f"Driver stopped. Inspect saved progress with orchestra status {run_id}.")
                stop_reported = True
    finally:
        if settings:
            termios.tcsetattr(fd, termios.TCSANOW, settings)
