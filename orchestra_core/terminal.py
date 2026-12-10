"""Presentation for a person running the workflow in a terminal."""
import os
import shutil
import sys
import threading
import time
import unicodedata
from contextlib import contextmanager, nullcontext
from pathlib import Path
from textwrap import wrap

from .live_input import LiveInput
from .watch import inspect_worker, status_attention, task_status

def cells(text):
    width = 0
    for ch in text:
        if unicodedata.category(ch) in ("Mn", "Me", "Cf"):
            continue
        width += 2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1
    return width


def preview(text, limit, ending):
    text = " ".join(text.split())
    if cells(text) <= limit:
        return text
    if limit <= len(ending):
        return ending[:limit]
    budget = limit - len(ending)
    for i, ch in enumerate(text):
        budget -= cells(ch)
        if budget < 0:
            prefix = text[:i].rstrip()
            whole, _, _ = prefix.rpartition(" ")
            if not ch.isspace() and i and not text[i - 1].isspace() and cells(whole) >= limit // 2:
                prefix = whole
            return prefix + ending
    return text


class Terminal:
    def __init__(self, stream):
        self.out = stream
        self.cursor_controls = os.environ.get("TERM") not in (None, "", "dumb")
        self.color = self.cursor_controls and "NO_COLOR" not in os.environ
        try:
            "─›…".encode(stream.encoding or "ascii")
            self.rule, self.arrow, self.ending = "─", "›", "…"
        except UnicodeEncodeError:
            self.rule, self.arrow, self.ending = "-", ">", "..."
        self.lock = threading.RLock()
        self.deferred_events = None
        self.footer_width = 0
        self.active = set()
        self.phase = ""
        self.explained = False
        self.new_activity = True
        self.editor = None
        self.draft = ""

    @classmethod
    def current(cls):
        return cls(sys.stdout) if sys.stdin.isatty() and sys.stdout.isatty() else None

    @property
    def size(self):
        try:
            size = os.get_terminal_size(self.out.fileno())
            if size.columns > 0 and size.lines > 0:
                return size
        except OSError:
            pass
        return shutil.get_terminal_size()

    @property
    def width(self):
        return max(1, min(88, self.size.columns - 1))

    def ink(self, text, code):
        return f"\033[{code}m{text}\033[0m" if self.color else text

    def line(self, text=""):
        print(text, file=self.out, flush=True)

    def gap(self):
        size = self.size
        if size.lines > 18 and size.columns >= 60:
            self.line()

    def heading(self, title, note="", code="1;36"):
        self.line()
        space = max(0, self.width - cells(title) - 2)
        note = preview(note, space, self.ending)
        trailing = self.width - cells(title) - (cells(note) + 2 if note else 0) - 2
        line = self.ink(title, code)
        if note:
            line += "  " + note
        if trailing >= 3:
            line += "  " + self.ink(self.rule * trailing, "2")
        self.line(line)

    def prose(self, text, prefix=""):
        indent = " " * len(prefix)
        for paragraph in text.split("\n"):
            lines = wrap(paragraph, width=max(1, self.width - len(indent)),
                         break_long_words=False, break_on_hyphens=False) or [""]
            for line in lines:
                self.line(prefix + line)
                prefix = indent

    def row(self, label, text, code):
        column = 11 if self.width >= 54 else 10
        prefix = label.ljust(max(len(label) + 2, column))
        lines = wrap(text, width=max(1, self.width - len(prefix)),
                     break_long_words=False, break_on_hyphens=False) or [""]
        self.line(self.ink(prefix, code) + lines[0])
        for line in lines[1:]:
            self.line(" " * len(prefix) + line)

    def hints(self, *items):
        line = ""
        for item in items:
            if line and len(line) + 3 + len(item) > self.width:
                self.line(line)
                line = ""
            line = line + "   " + item if line else item
        self.line(line)

    def welcome(self):
        self.heading("Orchestra", Path.cwd().name or "/")
        self.hints("/demo  Practice", "/resume  Continue", "/backend agy  Antigravity",
                   "/solo  Lead only", "/workers N  Team size", "/quit  Exit")

    def prompt(self, label, *, highlight=False):
        return self.ink(label, "1;7" if highlight else "1") + self.ink(" " + self.arrow + " ", "1;36")

    def session(self, state, prompted=False, show_task=True):
        if not prompted:
            self.heading("Orchestra", Path(state["workspace"]).name or "/")
        self.row("Run", f"{state['id']}  {state['backend']}", "2")
        size = state.get("team_size")
        if size is not None:
            self.row("Team", "Lead only" if size == 0 else f"{size} worker{'s' if size != 1 else ''}", "1")
        if state.get("worker_backends"):
            self.row("Workers", ", ".join(f"{name}={provider}" for name, provider in state["worker_backends"].items()), "1")
        if show_task:
            goal = preview(state["goals"][-1], max(1, self.width - 11), self.ending)
            self.row(f"Task {len(state['goals'])}", goal, "1")

    def decision(self, q):
        self.heading("Your decision", q["id"], "1;33")
        self.prose(q["text"])
        if q["options"]:
            self.gap()
            for index, option in enumerate(q["options"], 1):
                self.prose(option, f"  {index}. ")
        if q["recommendation"]:
            self.gap()
            self.line(self.ink("Lead suggests", "1"))
            self.prose(q["recommendation"])

    def conclusion(self, result):
        self.heading("Lead conclusion", code="1;32")
        self.line(result)

    def outcome(self, state):
        if state["phase"] == "waiting":
            self.decision(state["questions"][-1])
        elif state["phase"] == "done":
            self.conclusion(state["result"])

    def next_prompt(self, state):
        self.outcome(state)
        self.gap()
        if state["phase"] == "waiting":
            hint = "Number or text" if state["questions"][-1]["options"] else "In your own words"
            label = "Answer"
        elif state["backend"] == "demo":
            hint, label = "Next exhibition", "Guest count"
        else:
            hint, label = "Continue with this team", "Next task"
        self.hints(hint, "/quit to leave")
        return self.prompt(label)

    @staticmethod
    def handoff(task, worker, inputs):
        text = f"{task}  {worker}"
        if inputs:
            text += "  from " + ", ".join(inputs)
        return text

    def status(self, state, phase, resume):
        self.session(state, show_task=False)
        self.row("Status", phase, "1")
        attention = status_attention(state)
        if attention:
            self.heading("Needs attention", code="1;33")
            for line in attention:
                self.prose(line)
        self.row("Workspace", state["workspace"], "1")
        self.row(f"Task {len(state['goals'])}", state["goals"][-1], "1")
        if state["error"]:
            self.row("Error", state["error"], "1;31")
        self.heading("Sessions")
        for name, actor in [("Lead", state["lead"]), *state["workers"].items()]:
            thread = actor["thread"] or "pending"
            if cells(name + thread) + 2 <= self.width:
                self.line(self.ink(name, "1") + "  " + thread)
            else:
                self.line(self.ink(name, "1"))
                self.line(thread)
        if state["tasks"]:
            self.heading("Work")
            for task in state["tasks"]:
                self.row(task["status"].capitalize(), self.handoff(task["id"], task["worker"], task["inputs"]), "1")
                status = task_status(state, task, elapsed=True)
                if status != task["status"]:
                    self.prose(status, "  ")
                result = task.get("result") or {}
                self.prose(result.get("summary") or task["instruction"], "  ")
        if state["phase"] == "waiting":
            self.prose("To answer, run " + resume + ".")
        elif state["phase"] == "done":
            self.conclusion(state["result"])

    def teams(self, title, runs, progress, numbered=False):
        self.heading(title)
        if not runs:
            self.line("No saved teams yet.")
        for index, run in enumerate(runs, 1):
            prefix = f"{index}. " if numbered else ""
            self.line(self.ink(prefix + preview(run["goals"][-1], max(1, self.width - len(prefix)), self.ending), "1"))
            self.prose(f"{progress(run)}  {run['id']}  {run['backend']}  {run.get('updated') or run['created']}",
                       " " * len(prefix))

    def erase_line(self, painted, cursor=None):
        """Erase a line after reflow. An omitted cursor is on the next line."""
        if not self.cursor_controls:
            self.out.write("\r" + " " * min(painted, self.width) + "\r")
            return
        columns = self.size.columns
        last_row = (painted - 1) // columns
        up = last_row + 1 if cursor is None else min(cursor, painted - 1) // columns
        if up:
            self.out.write(f"\033[{up}A")
        self.out.write("\r\033[J" if last_row else "\r\033[K")

    def clear_footer(self):
        if self.editor:
            self.editor.erase()
        if self.footer_width:
            self.erase_line(self.footer_width, None if self.editor else self.footer_width)
            self.out.flush()
            self.footer_width = 0

    def observe_worker(self, store, run_id, selector):
        # LiveInput calls the viewer on its own reader thread. At a decision
        # prompt the foreground calls it directly. Only one reader owns stdin.
        with self.lock:
            self.clear_footer()
            self.deferred_events = []
            editor = self.editor
            if self.cursor_controls:
                self.out.write("\033[?1049h")
            else:
                self.line()
            self.out.flush()
        try:
            inspect_worker(store, run_id, selector, watch=True, stream=self.out, stop=editor.stop if editor else None)
        finally:
            with self.lock:
                if self.cursor_controls:
                    self.out.write("\033[?1049l")
                else:
                    self.line("Back to the lead.")
                events, self.deferred_events = self.deferred_events, None
                for event in events:
                    self.report(event)
                if editor and not editor.stop.is_set():
                    editor.draw()
                self.out.flush()

    def report(self, event):
        kind = event["kind"]
        with self.lock:
            if self.deferred_events is not None:
                self.deferred_events.append(event)
                return
            self.clear_footer()
            self.last_update = time.monotonic()
            if self.new_activity and kind in ("lead", "review", "work", "retry", "error"):
                self.heading("Team activity")
                if not self.explained:
                    self.prose("Message the lead while the team works. /status shows progress. /worker NAME opens a view. /help lists commands.")
                    self.explained = True
                self.new_activity = False
            if kind == "lead":
                self.phase = "Lead is working"
                self.row("Lead", "Working on your task", "1;36")
            elif kind == "delegate":
                self.row("Plan", preview(event["text"], max(1, (self.width - 11) * 2), self.ending), "1;36")
            elif kind == "followup":
                self.row("Next task", preview(event["text"], max(1, self.width - 11), self.ending), "1")
            elif kind == "work":
                self.phase = "Team is working"
                self.active.add(event["task"])
                self.row("Working", self.handoff(event["task"], event["actor"], event["inputs"]), "1;36")
            elif kind == "delivered":
                self.active.discard(event["task"])
                self.row("Received", self.handoff(event["task"], event["actor"], ()), "32")
            elif kind == "subagent":
                tool = (event.get("detail") or {}).get("tool", "")
                self.row("Subagent", (event["actor"] + "  " + tool).rstrip(), "36")
            elif kind == "operator":
                self.row("Saved", event["message_id"] + "  " + event["text"], "1;33")
            elif kind == "queued":
                self.row("Queued", event["text"], "1;33")
            elif kind in ("review", "adjusted", "replan", "rejected"):
                if kind == "review" and not self.active:
                    self.phase = "Lead is reviewing"
                self.row(kind.capitalize(), event["text"], "1;33")
            elif kind in ("checkpoint", "recheck", "peer_ask", "peer_reply", "peer_work", "use_delivery"):
                if kind == "peer_work":
                    self.active.add(event["task"])
                else:
                    self.active.discard(event["task"])
                label = {"peer_ask": "Peer asks", "peer_reply": "Peer reply", "peer_work": "Peer work",
                         "use_delivery": "Input"}.get(kind, kind.capitalize())
                self.row(label, event["text"], "36")
            elif kind == "prior_conclusion":
                self.conclusion(event["text"])
            elif kind in ("retry", "error", "permission"):
                self.row(kind.capitalize(), event["text"], "1;31" if kind == "error" else "33")
            if kind in ("ask", "finish", "error", "interrupted"):
                self.phase = ""
            if self.editor:
                self.editor.draw()

    def tick(self, started):
        with self.lock:
            now = time.monotonic()
            if self.deferred_events is not None or not self.phase or now - self.last_update < 3:
                return
            count = len(self.active)
            label = (f"{count} worker{'s' if count != 1 else ''} active" if count else self.phase)
            minutes, seconds = divmod(int(now - started), 60)
            elapsed = f"{minutes:02}:{seconds:02}"
            line = f"{elapsed}  {label}"
            if len(line) > self.width:
                line = elapsed[:self.width]
            self.clear_footer()
            self.out.write(self.ink(line, "36"))
            self.footer_width = len(line)
            if self.editor:
                self.out.write("\n")
                self.editor.draw()
            else:
                self.out.flush()

    @contextmanager
    def working(self, runner=None):
        self.new_activity = True
        self.phase = ""
        self.active.clear()
        input_mode = LiveInput(self, runner) if runner is not None else nullcontext()
        if not self.color:
            with input_mode:
                yield
            return
        stop = threading.Event()
        started = self.last_update = time.monotonic()

        def refresh():
            while not stop.wait(1):
                self.tick(started)

        clock = threading.Thread(target=refresh, daemon=True)
        clock.start()
        try:
            with input_mode:
                yield
        finally:
            stop.set()
            clock.join()
            self.clear_footer()
