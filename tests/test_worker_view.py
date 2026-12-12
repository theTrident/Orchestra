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
from contextlib import ExitStack, contextmanager
from io import StringIO
from pathlib import Path
from unittest.mock import patch

from orchestra_core.store import Store
from orchestra_core.watch import inspect_worker, inspection, status_attention, worker_view


ROOT = Path(__file__).resolve().parents[1]


class WorkerViews(unittest.TestCase):
    def test_pipe_follows_work_started_as_the_observer_opens(self):
        for phase in ("waiting", "done"):
            with self.subTest(phase=phase), tempfile.TemporaryDirectory() as folder:
                store = Store(Path(folder) / "state")
                run = store.create("Check totals", folder, "demo")
                state = store.read(run)
                task = dict(id="T1", worker="audit", status="done", inputs=[], instruction="Count")
                state.update(phase=phase, workers={"audit": {}}, tasks=[task])
                store.save(state)

                def start_on_open(run_id):
                    initial = read(run_id)
                    if initial["phase"] == phase and len(initial["tasks"]) == 1:
                        state["tasks"].append(dict(task, id="T2", status="running"))
                        state["phase"] = "workers"
                        store.save(state)
                    return initial

                def finish(_delay):
                    state["tasks"][1].update(status="done", result=dict(summary="Confirmed", evidence=[]))
                    state["events"].append(dict(kind="delivered", actor="audit", task="T2"))
                    state["phase"] = "done"
                    store.save(state)

                output = StringIO()
                read = store.read
                with (store.lock(run), patch.object(sys, "stdin", StringIO()),
                      patch.object(store, "read", side_effect=start_on_open),
                      patch("orchestra_core.watch.time.sleep", side_effect=finish)):
                    inspect_worker(store, run, "audit", watch=True, stream=output)
                self.assertEqual(output.getvalue().count("Delivery T2  Confirmed"), 1)

    def test_pipe_follows_a_retry_started_between_the_lock_check_and_snapshot(self):
        for finish_before_probe in (False, True):
            with self.subTest(finish_before_probe=finish_before_probe):
                self._check_pipe_retry(finish_before_probe)

    def _check_pipe_retry(self, finish_before_probe):
        with tempfile.TemporaryDirectory() as folder, ExitStack() as driver:
            store = Store(Path(folder) / "state")
            run = store.create("Compile", folder, "demo")
            state = store.read(run)
            task = dict(id="T1", worker="build", status="running", inputs=[], instruction="Compile")
            state.update(phase="workers", workers={"build": {}}, tasks=[task])
            with store.lock(run):
                store.save(state)
            probe = store.driver_active

            def restart(directory):
                if finish_before_probe and state["events"] and task["status"] == "running":
                    finish(0)
                active = probe(directory)
                if not state["events"]:
                    driver.enter_context(store.lock(run))
                    state["events"].append(dict(at=state["created"], kind="retry", text="Retrying"))
                    store.save(state)
                return active

            def finish(_delay):
                self.assertEqual(task["status"], "running")
                task.update(status="done", result=dict(summary="Compiled", evidence=[]))
                state["phase"] = "done"
                state["events"].append(dict(at=state["created"], kind="delivered", actor="build", task="T1"))
                store.save(state)
                driver.close()

            output = StringIO()
            with (patch.object(sys, "stdin", StringIO()), patch.object(store, "driver_active", side_effect=restart),
                  patch("orchestra_core.watch.time.sleep", side_effect=finish)):
                inspect_worker(store, run, "T1", watch=True, stream=output)
            self.assertNotIn("Driver stopped.", output.getvalue())
            self.assertEqual(output.getvalue().count("Delivery  Compiled"), 1)

    def test_pipe_keeps_following_after_a_sibling_failure(self):
        with tempfile.TemporaryDirectory() as folder, ExitStack() as driver:
            store = Store(Path(folder) / "state")
            run = store.create("Inspect two builds", folder, "demo")
            driver.enter_context(store.lock(run))
            state = store.read(run)
            task = dict(id="T1", worker="writer", status="running", inputs=[], instruction="Compile")
            state.update(phase="workers", workers={"writer": {}, "checker": {}}, error="T2 failed",
                         tasks=[task, dict(id="T2", worker="checker", status="error", inputs=[], instruction="Check")])
            store.save(state)

            def finish(_delay):
                self.assertEqual(task["status"], "running")
                store.trace(run, "writer", dict(at=state["created"], task="T1", text="Finished compilation"))
                task.update(status="done", result=dict(summary="Published artifact", evidence=[]))
                state["events"].append(dict(at=state["created"], kind="delivered", actor="writer", task="T1", text="Delivered"))
                store.save(state)
                driver.close()

            output = StringIO()
            with patch.object(sys, "stdin", StringIO()), patch("orchestra_core.watch.time.sleep", side_effect=finish):
                inspect_worker(store, run, "writer", watch=True, stream=output)
            self.assertEqual(output.getvalue().count("Finished compilation"), 1)
            self.assertEqual(output.getvalue().count("Delivery T1  Published artifact"), 1)
            self.assertNotIn("Driver stopped.", output.getvalue())

    def test_stopped_driver_after_sibling_failure_reports_only_running_turns(self):
        with tempfile.TemporaryDirectory() as folder:
            store = Store(Path(folder) / "state")
            run = store.create("Inspect interrupted build and review", folder, "demo")
            state = store.read(run)
            state.update(phase="workers", error="T3 failed",
                         workers={"build": {}, "review": {}, "test": {}, "writer": {}})
            for tid, worker, status in (("T1", "build", "running"), ("T2", "review", "done"),
                                        ("T3", "test", "error"), ("T4", "build", "ready"),
                                        ("T5", "writer", "waiting_peer")):
                state["tasks"].append(dict(id=tid, worker=worker, status=status, inputs=[], instruction="Check"))
            state["peer_requests"] = [dict(id="P1", requester="T5", source="writer", target_task="T2",
                                           worker="review", status="running", question="Review the build?")]
            with store.lock(run):
                store.save(state)
            for selector in ("T1", "build", "T2", "review", "T3", "test", "T4", "T5"):
                with (self.subTest(selector=selector), patch.object(sys, "stdin", StringIO()),
                      patch.object(store, "read", wraps=store.read) as read):
                    output = StringIO()
                    inspect_worker(store, run, selector, watch=True, stream=output)
                    read.assert_called_once_with(run)
                    expected = 1 if selector in ("T1", "build", "T2", "review") else 0
                    self.assertEqual(output.getvalue().count("Driver stopped."), expected)

    def test_pipe_drains_a_final_trace_written_between_polls(self):
        for phase in ("waiting", "done"):
            with self.subTest(phase=phase), tempfile.TemporaryDirectory() as folder:
                store = Store(Path(folder) / "state")
                run = store.create("Check the final compiler output", folder, "demo")
                state = store.read(run)
                task = dict(id="T1", worker="build", status="running", inputs=[], instruction="Compile")
                state.update(phase="workers", workers={"build": {}}, tasks=[task])
                store.save(state)
                path = store.trace_path(run, "build")
                store.trace(run, "build", dict(at=state["created"], task="T1", text="Started compilation"))
                original_open = Path.open
                reads = 0

                @contextmanager
                def open_trace():
                    nonlocal reads
                    with original_open(path, "rb") as log:
                        yield log
                    reads += 1
                    if reads == 2:  # The first live read completed just before the final write.
                        store.trace(run, "build", dict(at=state["created"], task="T1", text="Final diagnostic"))
                        task.update(status="done", result=dict(summary="Build complete", evidence=[]))
                        state["events"].append(dict(at=state["created"], kind="delivered", actor="build", task="T1", text="Delivered"))
                        state["phase"] = phase
                        store.save(state)

                def opened(file, *args, **kwargs):
                    return open_trace() if file == path and args == ("rb",) else original_open(file, *args, **kwargs)

                output = StringIO()
                with (store.lock(run), patch.object(sys, "stdin", StringIO()), patch.object(Path, "open", opened),
                      patch("orchestra_core.watch.time.sleep", side_effect=[None] * 4)):
                    inspect_worker(store, run, "T1", watch=True, stream=output)
                text = output.getvalue()
                self.assertEqual(text.count("Final diagnostic"), 1)
                self.assertEqual(text.count("Delivery  Build complete"), 1)
                self.assertLess(text.index("Final diagnostic"), text.index("Delivery  Build complete"))

    def test_snapshot_stops_after_six_matching_events_and_prints_them_in_order(self):
        with tempfile.TemporaryDirectory() as folder:
            store = Store(Path(folder) / "state")
            run = store.create("Review build permissions", folder, "demo")
            state = store.read(run)
            state["workers"] = {"build": {}, "audit": {}}
            for number, worker in enumerate(state["workers"], 1):
                state["tasks"].append(dict(id=f"T{number}", worker=worker, status="done", inputs=[], instruction="Check"))

            def event(kind, worker, tid, text):
                return dict(kind=kind, actor=worker, task=tid, at=state["created"], text=text)

            class ArchivedEvent(dict):
                def __getitem__(self, key):
                    raise AssertionError("Older events should remain untouched once the view is full")

            state["events"] = [ArchivedEvent(event("thread", "build", "T1", "Old build")) for _ in range(100)]
            for number in range(8):
                state["events"].extend([event("permission", "build", "T1", f"Build {number}"),
                                        event("permission", "audit", "T2", "Audit only"),
                                        event("work", "build", "T1", "Started")])
            expected = [f"{state['created'][11:19]}  permission  Build {n}" for n in range(2, 8)]
            with patch.object(store, "read", return_value=state):
                for selector in ("build", "T1"):
                    with self.subTest(selector=selector):
                        output = StringIO()
                        inspect_worker(store, run, selector, stream=output)
                        rows = [line for line in output.getvalue().splitlines() if line.startswith(state["created"][11:19])]
                        self.assertEqual(rows, expected)

    def test_sparse_peer_history_does_not_rescan_requests_for_each_event(self):
        class Requests(list):
            scans = 0

            def __iter__(self):
                self.scans += 1
                return super().__iter__()

        with tempfile.TemporaryDirectory() as folder:
            store = Store(Path(folder) / "state")
            run = store.create("Audit counts", folder, "demo")
            state = store.read(run)
            state["tasks"] = [dict(id="T1", worker="audit", status="done", inputs=[], instruction="Audit")]
            requests = state["peer_requests"] = Requests()
            for i in range(1, 101):
                source = "audit" if i == 1 else "review"
                requests.append(dict(id=f"P{i}", source=source, requester=f"T{i}", worker="build",
                                     target_task="T101", question="Confirm the count"))
                state["events"].append(dict(kind="peer_work", actor="build", task="T101", request=f"P{i}",
                                            text=f"Answering P{i}", at=state["created"]))
            with patch.object(store, "read", return_value=state):
                for selector in ("T1", "audit"):
                    with self.subTest(selector=selector):
                        requests.scans = 0
                        output = StringIO()
                        inspect_worker(store, run, selector, stream=output)
                        self.assertEqual(output.getvalue().count("Answering"), 1)
                        self.assertIn("Answering P1\n", output.getvalue())
                        self.assertLessEqual(requests.scans, 2)

    def test_trace_tail_finds_sparse_tasks_across_large_and_incomplete_rows(self):
        with tempfile.TemporaryDirectory() as folder:
            store = Store(Path(folder) / "state")
            run = store.create("Inspect compiler diagnostics", folder, "demo")
            state = store.read(run)
            state["workers"] = {"build": {"thread": "build"}}
            for tid in ("T1", "T2"):
                state["tasks"].append(dict(id=tid, worker="build", inputs=[], instruction="Compile", status="running"))
            store.save(state)
            at = state["created"]
            rows = []
            for batch in range(8):
                rows.append(("T1", f"compiler pass {batch}"))
                rows.extend(("T2", f"compiling module {batch}/{i}") for i in range(256))
            rows.extend([("T1", "begin " + "\U0001f4c4" * 20000 + " end"), ("T2", "final module")])
            path = store.trace_path(run, "build")
            with path.open("wb") as trace:
                for tid, message in rows:
                    row = dict(at=at, task=tid, text=message)
                    trace.write(json.dumps(row, ensure_ascii=False).encode() + b"\n")
                trace.write(b"{malformed}\n\xff\n\n")
                unfinished = dict(at=at, task="T1", text="unfinished" * 4000)
                trace.write(json.dumps(unfinished).encode())
            for selector in ("T1", "build"):
                with self.subTest(selector=selector):
                    output = StringIO()
                    with patch("orchestra_core.watch.json.loads", wraps=json.loads) as decode:
                        inspect_worker(store, run, selector, stream=output)
                    expected = [f"{at[11:19]}  {tid}  {message}" for tid, message in rows
                                if selector == "build" or tid == selector][-8:]
                    emitted = [line for line in output.getvalue().splitlines() if line.startswith(at[11:19])]
                    self.assertEqual(emitted, expected)
                    if selector == "build":
                        self.assertLess(decode.call_count, len(rows) // 2,
                                        "The latest worker activity is available near the end of the trace")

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
            loads = json.loads
            appended = False
            def append_during_scan(line):
                nonlocal appended
                if isinstance(line, bytes) and not appended:
                    appended = True
                    with path.open("ab") as writer:
                        writer.write(first[split:])
                        for text in live[1:]:
                            writer.write(row("T1", text))
                return loads(line)
            def finish_run(_delay):
                state["phase"] = "done"
                store.save(state)
            with (patch.object(sys, "stdin", StringIO()), patch.object(json, "loads", side_effect=append_during_scan),
                  patch("orchestra_core.watch.time.sleep", side_effect=finish_run)):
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
                        t.update(status="done", result={"summary": "Checks passed", "evidence": [f"report-{i}"]})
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
            self.assertEqual([line for line in pinned.splitlines() if line.startswith("Delivery")],
                             ["Delivery  Checks passed"])
            self.assertEqual([line for line in following.splitlines() if line.startswith("Delivery")],
                             ["Delivery T1  Checks passed", "Delivery T2  Checks passed"])
            for field in ("permission", "command", "report", "tail"):
                self.assertIn(f"{field}-1", pinned)
                self.assertNotIn(f"{field}-2", pinned)
                self.assertIn(f"{field}-2", following)
            self.assertIn("Delivery T2  Checks passed", worker_view(state, "audit").splitlines())
