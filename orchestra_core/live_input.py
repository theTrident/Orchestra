"""A one-line operator prompt while the scheduler owns the foreground."""
import codecs
import os
import select
import sys
import termios
import threading

from .store import StaleDraft, WorkflowError
from .watch import inspection, plain


class LiveInput:
    def __init__(self, view, runner):
        self.view, self.runner = view, runner
        self.fd = sys.stdin.fileno()
        self.stop = threading.Event()
        self.text = ""
        self.cursor = 0
        self.painted = self.caret = 0
        self.prompt = view.prompt("Lead", highlight=True)
        self.escape = ""
        self.assignment = None
        self.decoder = codecs.getincrementaldecoder(sys.stdin.encoding or "utf-8")(errors="replace")

    def erase(self):
        if self.painted:
            self.view.erase_line(self.painted, self.caret)
            self.painted = 0

    def draw(self):
        from .terminal import cells
        self.erase()
        prompt_width = cells(plain(self.prompt))
        room = max(0, self.view.width - prompt_width)
        before, after = self.text[:self.cursor], self.text[self.cursor:]
        start, used = len(before), 0
        while start and used + cells(before[start-1]) <= room:
            start -= 1
            used += cells(before[start])
        self.caret = prompt_width + used
        end = 0
        while end < len(after) and used + cells(after[end]) <= room:
            used += cells(after[end])
            end += 1
        self.painted = prompt_width + used
        self.view.out.write(self.prompt + before[start:] + after[:end] + "\b" * (self.painted - self.caret))
        self.view.out.flush()

    def submit(self, line, assignment):
        try:
            message = inspection(self.runner.store, self.runner.state["id"], line, active=True, inline=self.view.observe_worker)
            if message is None:
                message = self.runner.submit(line, expected_assignment=assignment)
        except StaleDraft as exc:
            message = str(exc)
            with self.view.lock:
                self.text, self.cursor = line, len(line)
                self.assignment = len(self.runner.state["goals"])
        except (WorkflowError, OSError, ValueError) as exc:
            message = str(exc)
        if message:
            with self.view.lock:
                self.view.clear_footer()
                self.view.prose(plain(message))
                self.draw()

    def key(self, ch):
        if self.escape or ch == "\x1b":
            self.escape += ch
            seq = self.escape
            if seq in ("\x1b", "\x1b[", "\x1bO") or (seq.startswith("\x1b[") and ch in "0123456789;"):
                return
            self.escape = ""
            if seq in ("\x1b[D", "\x1bOD"):
                self.cursor = max(0, self.cursor-1)
            elif seq in ("\x1b[C", "\x1bOC"):
                self.cursor = min(len(self.text), self.cursor+1)
            elif seq in ("\x1b[H", "\x1bOH"):
                self.cursor = 0
            elif seq in ("\x1b[F", "\x1bOF"):
                self.cursor = len(self.text)
            elif seq == "\x1b[3~":
                self.text = self.text[:self.cursor] + self.text[self.cursor+1:]
            return
        if ch in ("\x7f", "\b"):
            if self.cursor:
                self.text = self.text[:self.cursor-1] + self.text[self.cursor:]
                self.cursor -= 1
        elif ch == "\x15":
            self.text, self.cursor = self.text[self.cursor:], 0
        elif ch == "\x01":
            self.cursor = 0
        elif ch == "\x05":
            self.cursor = len(self.text)
        elif ch.isprintable():
            self.text = self.text[:self.cursor] + ch + self.text[self.cursor:]
            self.cursor += 1

    def read(self):
        while not self.stop.is_set():
            if not select.select([self.fd], [], [], 0.05)[0]:
                continue
            data = os.read(self.fd, 1)
            if not data:
                return
            for ch in self.decoder.decode(data):
                line = ""
                with self.view.lock:
                    if not self.text:
                        self.assignment = len(self.runner.state["goals"])
                    assignment = self.assignment
                    if ch in "\r\n":
                        line = self.text.strip()
                        self.text, self.cursor, self.escape = "", 0, ""
                    else:
                        self.key(ch)
                    self.draw()
                if line:
                    self.submit(line, assignment)

    def __enter__(self):
        self.original = termios.tcgetattr(self.fd)
        mode = termios.tcgetattr(self.fd)
        mode[3] &= ~(termios.ECHO | termios.ICANON)
        mode[6][termios.VMIN], mode[6][termios.VTIME] = 1, 0
        termios.tcsetattr(self.fd, termios.TCSANOW, mode)
        self.thread = threading.Thread(target=self.read, daemon=True)
        with self.view.lock:
            self.view.editor = self
            self.draw()
        self.thread.start()
        return self

    def __exit__(self, *exc):
        self.stop.set()
        try:
            self.thread.join()
            with self.view.lock:
                self.view.clear_footer()
                self.view.editor = None
                self.view.out.flush()
                if self.text.strip():
                    self.view.draft = self.text if self.text.startswith("/") else "/lead " + self.text
        finally:
            termios.tcsetattr(self.fd, termios.TCSANOW, self.original)
