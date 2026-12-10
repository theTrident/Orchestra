"""Check interactive worker focus on a regular terminal and task-scoped activity."""
import json
import os
import select
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from io import StringIO
from pathlib import Path
from unittest.mock import patch

from orchestra_core.store import Store
from orchestra_core.watch import inspect_worker, inspection, status_attention


ROOT = Path(__file__).resolve().parents[1]


class WorkerViews(unittest.TestCase):
    def test_trace_keeps_eight_matching_rows_then_streams_complete_new_rows(self):
        with tempfile.TemporaryDirectory() as folder:
            store = Store(Path(folder) / "state")
            run = store.create("Check build output", folder, "demo")
            state = store.read(run)
            state["phase"] = "workers"
            state["workers"] = {"build": {"thread": "build"}}
            for tid in ("T1", "T2"):
                state["tasks"].append(dict(id=tid, worker="build", inputs=[], instruction="Compile", status="running"))
            store.save(state)
            path = store.trace_path(run, "build")
            def row(tid, text):
                return (json.dumps(dict(at=state["created"], task=tid, text=text), ensure_ascii=False) + "\n").encode()
            history = [f"build-history-{i}" for i in range(12)]
            live = ["build-live-✓", *(f"build-live-{i}" for i in range(10))]
            first = row("T1", live[0])
            split = first.index("✓".encode()) + 1
            with path.open("wb") as writer:
                for text in history:
                    writer.write(row("T1", text))
                    writer.write(row("T2", "other task"))
                writer.write(first[:split])
            output = StringIO()
            def finish_write(_delay):
                with path.open("ab") as writer:
                    writer.write(first[split:])
                    for text in live[1:]:
                        writer.write(row("T1", text))
                state["phase"] = "done"
                store.save(state)
            with patch.object(sys, "stdin", StringIO()), patch("orchestra_core.watch.time.sleep", side_effect=finish_write):
                inspect_worker(store, run, "T1", watch=True, stream=output)
            emitted = [line.split("  T1  ", 1)[1] for line in output.getvalue().splitlines() if "  T1  " in line]
            self.assertEqual(emitted, history[-8:] + live)
            self.assertNotIn("other task", output.getvalue())

    def test_attention_shows_each_failed_turn_and_ignores_old_errors(self):
        state = dict(phase="workers", lead={"status": "error"}, error="last provider error",
                     tasks=[dict(id="T1", worker="build", status="error"),
                            dict(id="T2", worker="test", status="ready", error="previous attempt")],
                     peer_requests=[dict(id="P1", worker="review", status="error", target_task="T4"),
                                    dict(id="P2", worker="audit", status="ready", error="previous attempt")])
        text = "\n".join(status_attention(state))
        for current in ("lead", "T1", "build", "P1", "review"):
            self.assertIn(current.lower(), text.lower())
        self.assertIn("/worker T4", text)
        self.assertNotIn("/worker P1", text)
        for old in ("T2", "P2", "previous attempt", "last provider error"):
            self.assertNotIn(old, text)
        state["lead"]["status"] = state["tasks"][0]["status"] = state["peer_requests"][0]["status"] = "ready"
        self.assertTrue(status_attention(state))  # A provider can fail before it starts a turn.
        state["error"] = None
        self.assertEqual(status_attention(state), [])

    def test_attention_follows_the_current_decision_and_incomplete_handoff(self):
        question = dict(id="Q3", kind="rework", text="Continue the task?", options=["Stop", "Continue once"],
                        recommendation="Stop", answer=None)
        state = dict(phase="workers", lead={"status": "ready"},
                     tasks=[dict(id="T1", worker="build", status="running"),
                            dict(id="T2", worker="test", status="ready", inputs=["T1"]),
                            dict(id="T3", worker="audit", status="done", result={"outcome": "needs_input"})],
                     questions=[dict(question, id="Q1", answer="Stop"),
                                dict(question, id="Q2", text="Old decision", superseded=True)])
        self.assertEqual(status_attention(state), [])
        state["phase"] = "waiting"
        state["questions"].append(question)
        text = "\n".join(status_attention(state))
        for current in ("Q3", question["text"], *question["options"]):
            self.assertIn(current, text)
        for old in ("Q1", "Q2", "Old decision"):
            self.assertNotIn(old, text)
        question["answer"] = "Stop"
        state.update(phase="done", acceptance_status="incomplete")
        text = "\n".join(status_attention(state))
        self.assertIn("handoff", text.lower())
        self.assertNotIn("Q3", text)

    def test_plain_terminal_returns_to_running_decision_and_finished_prompts(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        work = Path(temp.name)
        provider = work / "fixture"
        shutil.copyfile(ROOT / "tests/fixtures/codex_wait.py", provider)
        provider.chmod(0o700)
        (work / "ask-after-workers").touch()
        env = dict(os.environ, ORCHESTRA_HOME=str(work / "state"), ORCHESTRA_CODEX_BIN=str(provider),
                   TMUX="", TMUX_PANE="", TERM="xterm", PYTHONDONTWRITEBYTECODE="1")
        master, slave = os.openpty()
        self.addCleanup(os.close, master)
        with os.fdopen(slave, "rb+", buffering=0) as terminal:
            proc = subprocess.Popen([ROOT / "orchestra", "start", "--interactive", "Compare two receipts"],
                                    cwd=work, env=env, stdin=terminal, stdout=terminal, stderr=terminal)
        def cleanup():
            (work / "release").touch()
            if proc.poll() is None:
                proc.terminate()
            proc.wait(timeout=8)
        self.addCleanup(cleanup)
        pending = bytearray()
        def wait_for(needle):
            end = time.monotonic() + 12
            while needle not in pending:
                self.assertGreater(end - time.monotonic(), 0, (needle, bytes(pending[-2000:])))
                if select.select([master], [], [], 0.1)[0]:
                    pending.extend(os.read(master, 8192))
            del pending[:pending.index(needle) + len(needle)]
        def send(text):
            os.write(master, text.encode())
        wait_for(b"T2  slow")
        send("/worker T2\n")
        wait_for(b"Live view. Press q")
        wait_for(b"printf fixture-count")
        send("q")
        wait_for(b"\x1b[?1049l")
        send("/worker slow\n")
        wait_for(b"All tasks")
        (work / "release").touch()
        wait_for(b"\x1b[?1049l")
        wait_for(b"Which receipt?")
        wait_for(b"Answer")
        send("/worker T2\n")
        wait_for(b"Live view. Press q")
        send("q")
        wait_for(b"Which receipt?")
        send("1\n")
        wait_for(b"Next task")
        send("/worker slow\n")
        wait_for(b"Live view. Press q")
        send("q")
        wait_for(b"Next task")
        send("/quit\n")
        self.assertEqual(proc.wait(timeout=8), 0)
        state = json.loads(next((work / "state").glob("*/state.json")).read_text())
        self.assertEqual(state["questions"][0]["answer"], "First")
        self.assertEqual(state["goals"], ["Compare two receipts"])
        self.assertEqual(state.get("operator_messages", []), [])

    def test_pinned_task_filters_old_and_new_events_and_trace_while_name_follows(self):
        with tempfile.TemporaryDirectory() as folder:
            store = Store(Path(folder) / "state")
            run = store.create("Check two versions", folder, "demo")
            state = store.read(run)
            state["phase"] = "workers"
            state["workers"] = {"audit": {"thread": "audit"}}
            for i in (1, 2):
                tid = f"T{i}"
                state["tasks"].append(dict(id=tid, worker="audit", inputs=[], instruction=f"order {i}", status="running"))
                state["events"].append(dict(at=state["created"], kind="permission", task=tid, actor="audit", text=f"permission-{i}"))
                store.trace(run, "audit", dict(at=state["created"], task=tid, text=f"command-{i}"))
            store.save(state)

            class Capture(StringIO):
                def __init__(self):
                    super().__init__()
                    self.ready = threading.Event()
                    self.blocked = threading.Event()
                    self.adjusted = threading.Event()
                def write(self, text):
                    if "command-" in text:
                        self.ready.set()
                    if "waiting for" in text:
                        self.blocked.set()
                    if "Confirm the same budget" in text:
                        self.adjusted.set()
                    return super().write(text)

            views = [(selector, Capture()) for selector in ("T1", "audit")]
            threads = [threading.Thread(target=inspect_worker, args=(store, run, selector, True),
                                        kwargs={"stream": output}) for selector, output in views]
            # A pipeline follows until the team completes without competing for a TTY.
            with patch.object(sys, "stdin", StringIO("")), patch.dict(os.environ, TMUX="test", TMUX_PANE="%0"):
                snapshot = inspection(store, run, "/worker T1", active=True,
                                      inline=lambda *_: self.fail("A pipe cannot open an interactive viewer"))
                self.assertIn("T1  audit", snapshot)
                self.assertIn(f"orchestra worker T1 --run {run} --watch", snapshot)
                for thread in threads:
                    thread.start()
                try:
                    for _, output in views:
                        self.assertTrue(output.ready.wait(3))
                    state["tasks"][0]["status"] = state["tasks"][1]["status"] = "ready"
                    state["dispatch_waits"] = {
                        "T1": dict(reason="waiting for build to release ledger", since=state["created"]),
                        "T2": dict(reason="waiting for T3", since=state["created"]),
                    }
                    store.save(state)
                    for _, output in views:
                        self.assertTrue(output.blocked.wait(3))
                    state["events"].append(dict(at=state["created"], kind="adjusted", affected=["T1", "T2"],
                                                text="Confirm the same budget"))
                    store.save(state)
                    for _, output in views:
                        self.assertTrue(output.adjusted.wait(3))
                    for i, t in enumerate(state["tasks"], 1):
                        t.update(status="done", result={"summary": f"result-{i}", "evidence": []})
                        state["events"].append(dict(at=state["created"], kind="delivered", task=t["id"],
                                                    actor="audit", text=f"done-{i}"))
                        store.trace(run, "audit", dict(at=state["created"], task=t["id"], text=f"tail-{i}"))
                finally:
                    state["phase"] = "done"
                    store.save(state)
                    for thread in threads:
                        thread.join(4)
                        self.assertFalse(thread.is_alive())
            pinned, following = [output.getvalue() for _, output in views]
            self.assertEqual(pinned.count("waiting for build to release ledger"), 1)
            self.assertNotIn("waiting for T3", pinned)
            self.assertEqual(following.count("waiting for T3"), 1)
            self.assertNotIn("waiting for build to release ledger", following)
            for field in ("permission", "command", "result", "tail"):
                self.assertIn(f"{field}-1", pinned)
                self.assertNotIn(f"{field}-2", pinned)
                self.assertIn(f"{field}-2", following)
