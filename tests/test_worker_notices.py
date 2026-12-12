"""One-way findings travel on the recipient's next scheduled turn."""
import sys
import tempfile
import threading
import unittest
from io import StringIO
from pathlib import Path
from unittest.mock import patch

from orchestra_core.coordination import plan_notices
from orchestra_core.demo import action, job, result
from orchestra_core.engine import Runner
from orchestra_core.store import Store, WorkflowError
from orchestra_core.watch import inspect_worker, worker_view
from test_coordination import Model


class WorkerNotices(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.store = Store(Path(work.name) / "state")
        self.run = self.store.create("Inspect the shipment", work.name, "fixture", team_size=2)

    def watch(self, selector, snapshots):
        state = next(snapshots)
        self.store.save(state)
        output = StringIO()
        with (self.store.lock(state["id"]), patch.object(sys, "stdin", StringIO()),
              patch("orchestra_core.watch.time.sleep", side_effect=lambda _: self.store.save(next(snapshots)))):
            inspect_worker(self.store, state["id"], selector, watch=True, stream=output)
        return output.getvalue().splitlines()

    def test_name_watch_stays_on_the_worker_when_its_name_becomes_a_task_id(self):
        def snapshots():
            state = self.store.read(self.run)
            state.update(phase="workers", workers={"T3": {}, "reviewer": {}, "editor": {}}, team_size=3)
            state["tasks"] = [dict(id="T1", worker="T3", status="done", inputs=[], instruction="Check")]
            yield state
            sender = dict(id="T3", worker="reviewer", status="done", inputs=[], instruction="Review")
            editor = dict(id="T2", worker="editor", status="done", inputs=[], instruction="Edit")
            state["tasks"].extend([editor, sender])
            state["worker_notices"] = plan_notices(state, 1, sender, [dict(recipient="editor", text="Editor only")])
            state["phase"] = "done"
            yield state

        lines = self.watch("T3", snapshots())
        self.assertFalse(any("Editor only" in line for line in lines))
        self.assertIn("Editor only", worker_view(self.store.read(self.run), "T3"))

    def test_idle_worker_sees_current_unread_notices_without_attaching_them_to_an_old_task(self):
        def snapshots():
            state = self.store.read(self.run)
            state["goals"].append("Check the next shipment")
            writer = dict(id="T3", worker="writer", assignment=2, status="running", inputs=[], instruction="Ship")
            state.update(phase="workers", workers={"writer": {}, "reviewer": {}}, tasks=[
                dict(writer, id="T1", assignment=1, status="done"),
                dict(id="T2", worker="reviewer", assignment=1, status="done", inputs=[], instruction="Review"),
                writer])
            yield state
            state["worker_notices"] = plan_notices(state, 2, writer, [dict(recipient="reviewer", text="Check row C")])
            writer["status"] = "done"
            state["phase"] = "done"
            yield state

        lines = self.watch("reviewer", snapshots())
        note = "Notice N1  writer (T3) -> reviewer  [unread]  Check row C"
        self.assertEqual(lines.count(note), 1)
        saved = self.store.read(self.run)
        self.assertIn(note, worker_view(saved, "reviewer"))
        self.assertNotIn(note, worker_view(saved, "T2"))
        self.assertFalse(saved["worker_notices"][0]["received"])
        saved["goals"].append("Third shipment")
        self.assertNotIn(note, worker_view(saved, "reviewer"))

    def test_watch_follows_notice_receipts_across_tasks_and_respects_pins(self):
        def task(tid, worker, assignment, status):
            return dict(id=tid, worker=worker, assignment=assignment, status=status,
                        inputs=[], instruction="Check the shipment")

        def snapshots(state):
            def send(source, recipient, text):
                note, = plan_notices(state, source["assignment"], source, [dict(recipient=recipient, text=text)])
                state["worker_notices"].append(note)
                return note

            old_writer = task("T1", "writer", 1, "done")
            old_reviewer = task("T2", "reviewer", 1, "done")
            writer = task("T3", "writer", 2, "running")
            reviewer = task("T4", "reviewer", 2, "running")
            state.update(phase="workers", team_size=3, workers={"writer": {}, "reviewer": {}, "editor": {}},
                         tasks=[old_writer, old_reviewer, writer, reviewer], worker_notices=[])
            state["goals"].append("Recheck the shipment")
            send(old_writer, "reviewer", "Archived receipt").update(received=True, received_task="T2")
            send(old_writer, "reviewer", "Expired finding")
            yield state

            incoming = send(writer, "reviewer", "Check row A")
            send(writer, "editor", "Private draft")
            yield state

            # Both reviews commit between consecutive watcher polls.
            incoming.update(received=True, received_task="T4")
            send(reviewer, "writer", "Row A checked")
            reviewer["status"] = "done"
            state["tasks"].append(task("T5", "reviewer", 2, "done"))
            send(writer, "reviewer", "Check row B").update(received=True, received_task="T5")
            yield state

            writer["status"] = "done"
            state["phase"] = "done"
            yield state

        common = ["Notice N3  writer (T3) -> reviewer  [unread]  Check row A",
                  "Notice N3  writer (T3) -> reviewer  [received in T4]  Check row A",
                  "Notice N5  reviewer (T4) -> writer  [unread]  Row A checked"]
        latest = "Notice N6  writer (T3) -> reviewer  [received in T5]  Check row B"
        for selector, expected in (("T4", common), ("reviewer", [*common, latest])):
            with self.subTest(selector=selector):
                run = self.store.create("Check the shipment", self.store.root.parent, "fixture", team_size=3)
                lines = self.watch(selector, snapshots(self.store.read(run)))
                notices = [line for line in lines if line.startswith("Notice ")]
                self.assertEqual(notices, expected)

    def test_notices_during_an_active_turn_wait_for_the_next_turn(self):
        reviewer_started, first_sent = threading.Event(), threading.Event()
        first_seen, second_sent = threading.Event(), threading.Event()
        seen = []

        def report(event):
            if event.get("actor") == "writer":
                if event["kind"] == "checkpoint":
                    first_sent.set()
                if event["kind"] == "delivered":
                    second_sent.set()

        def work(ctx):
            if ctx["worker"] == "writer":
                if ctx["checkpoint"] is None:
                    self.assertTrue(reviewer_started.wait(5))
                    return dict(result("Checked units", outcome="checkpoint"), peer="",
                                notices=[dict(recipient="reviewer", text="Count in items")])
                self.assertNotIn("notices", ctx["checkpoint"])
                self.assertTrue(first_seen.wait(5))
                return dict(result("Filed shipment"), notices=[dict(recipient="reviewer", text="Count in items"),
                                                               dict(recipient="reviewer", text="Use row B")])
            notices = ctx.get("notices", [])
            seen.append([note["id"] for note in notices])
            if len(seen) == 1:
                reviewer_started.set()
                self.assertTrue(first_sent.wait(5))
                return dict(result("Checked labels", outcome="checkpoint"), peer="")
            if len(seen) == 2:
                self.assertEqual(notices, [dict(id="N1", sender="writer", source_task="T1",
                                                source_revision=0, text="Count in items")])
                first_seen.set()
                self.assertTrue(second_sent.wait(5))
                return dict(result("Checked counts", outcome="checkpoint"), peer="")
            return result("Review complete")

        jobs = [job("writer", "File shipment"), job("reviewer", "Check inventory")]
        state = Runner(self.store, report, Model(jobs, work)).drive(self.run)
        self.assertEqual(seen, [[], ["N1"], ["N2"]])
        self.assertEqual([(item["received"], item["received_task"]) for item in state["worker_notices"]],
                         [(True, "T2"), (True, "T2")])
        self.assertEqual([task["inputs"] for task in state["tasks"]], [[], []])
        self.assertFalse(state.get("peer_requests"))
        self.assertNotIn("notices", state["tasks"][0]["result"])
        self.assertEqual(sum(e["kind"] == "work" for e in state["events"]), 5)

    def test_invalid_outbox_retries_the_same_inbox_and_unused_notices_expire_with_the_assignment(self):
        inboxes = []
        calls = []

        def work(ctx):
            calls.append(ctx["task_id"])
            if len(ctx["goals"]) == 2:
                self.assertFalse(ctx.get("notices"))
                return result("New shipment filed")
            if ctx["worker"] == "writer":
                return dict(result("Shipment filed"), notices=[dict(recipient="reviewer", text="Read row A")])
            self.assertNotIn("notices", ctx["inputs"][0]["result"])
            inboxes.append([item["id"] for item in ctx.get("notices", [])])
            notes = [dict(recipient="writer", text="Archive complete")]
            if len(inboxes) == 1:
                notes.append(dict(recipient="unknown", text="Check row B"))
            return dict(result("Review complete"), notices=notes)

        class Shipments(Model):
            def turn(self, role, thread, ctx, notify):
                if role == "lead" and len(ctx["goals"]) == 2 and not any(t["assignment"] == 2 for t in ctx["tasks"]):
                    return action("delegate", "File new shipment", [job("writer", "File again")])
                return super().turn(role, thread, ctx, notify)

        jobs = [job("writer", "File shipment"), job("reviewer", "Review shipment", "@writer")]
        model = Shipments(jobs, work)
        with self.assertRaises(WorkflowError):
            Runner(self.store, backend=model).drive(self.run)
        failed = self.store.read(self.run)
        original, = failed["worker_notices"]
        self.assertFalse(original["received"])
        self.assertIn("[unread]  Read row A", worker_view(failed, "reviewer"))
        self.assertEqual(failed["tasks"][1]["status"], "error")
        with self.assertRaisesRegex(WorkflowError, "retry"):
            Runner(self.store, backend=model).drive(self.run)
        done = Runner(self.store, backend=model).drive(self.run, retry=True)
        self.assertEqual(inboxes, [["N1"], ["N1"]])
        self.assertEqual(calls, ["T1", "T2", "T2"])
        self.assertEqual(done["tasks"][0], failed["tasks"][0])
        self.assertIn("[received in T2]  Read row A", worker_view(done, "writer"))
        self.assertEqual([(m["recipient"], m["received"]) for m in done["worker_notices"]],
                         [("reviewer", True), ("writer", False)])
        follow = Runner(self.store, backend=model).drive(self.run, followup="File another shipment")
        self.assertEqual(follow["phase"], "done")
        self.assertEqual(follow["worker_notices"], done["worker_notices"])
        self.assertNotIn("Archive complete", worker_view(follow, "T3"))
        self.assertEqual(calls[-1], "T3")

    def test_superseded_turn_neither_consumes_nor_publishes_a_notice(self):
        revised = threading.Event()
        seen = []

        def work(ctx):
            if ctx["worker"] == "writer":
                return dict(result("Shipment filed"), notices=[dict(recipient="reviewer", text="Read row A")])
            seen.append([item["id"] for item in ctx.get("notices", [])])
            if not ctx["constraints"]:
                runner.submit("Also check the supplier")
                self.assertTrue(revised.wait(5))
                return dict(result("Old review"), notices=[dict(recipient="writer", text="Obsolete finding")])
            self.assertNotIn("notices", ctx["checkpoint"])
            return result("Supplier checked")

        def review(ctx):
            return action("adjust", "Add supplier check", [job("reviewer", "Check the supplier", "@writer")])

        def report(event):
            if event["kind"] == "adjusted":
                revised.set()

        jobs = [job("writer", "File shipment"), job("reviewer", "Review shipment", "@writer")]
        runner = Runner(self.store, report, Model(jobs, work, review))
        state = runner.drive(self.run)
        self.assertEqual(seen, [["N1"], ["N1"]])
        notice, = state["worker_notices"]
        self.assertTrue(notice["received"])
        self.assertEqual(state["tasks"][1]["result"]["summary"], "Supplier checked")

    def test_recovery_uses_the_snapshot_on_each_side_of_a_turn_commit(self):
        jobs = [job("writer", "File shipment"), job("reviewer", "Check shipment", "@writer")]

        class CancellableModel(Model):
            def cancel(self):
                pass

        for failure, actor in (("save", "writer"), ("save", "reviewer"), ("report", "reviewer")):
            with self.subTest(failure=failure, actor=actor):
                run = self.store.create("Record the shipment", self.store.root.parent, "fixture", team_size=2)
                visits = []
                fired = False

                def work(ctx):
                    visits.append((ctx["worker"], [n["id"] for n in ctx.get("notices", [])]))
                    if ctx["worker"] == "writer":
                        return dict(result("Filed"), notices=[dict(recipient="reviewer", text="Use row A")])
                    return dict(result("Checked"), notices=[dict(recipient="writer", text="Check complete")])

                def maybe_fail(point, event):
                    nonlocal fired
                    if not fired and failure == point and event["kind"] == "delivered" and event["actor"] == actor:
                        fired = True
                        raise OSError("Injected I/O failure")

                save_snapshot = self.store.save

                def save(state):
                    maybe_fail("save", state["events"][-1])
                    save_snapshot(state)

                model = CancellableModel(jobs, work)
                runner = Runner(self.store, lambda event: maybe_fail("report", event), model)
                with patch.object(self.store, "save", side_effect=save):
                    with self.assertRaisesRegex((OSError, WorkflowError), "Injected I/O failure"):
                        runner.drive(run)
                self.assertTrue(fired)
                recovered_store = Store(self.store.root)
                saved = recovered_store.read(run)
                notes = [(n["id"], n["received"]) for n in saved.get("worker_notices", [])]
                if actor == "writer":
                    self.assertEqual(notes, [])
                    self.assertEqual(visits, [("writer", [])])
                elif failure == "save":
                    self.assertEqual(notes, [("N1", False)])
                else:
                    self.assertEqual(notes, [("N1", True), ("N2", False)])
                    self.assertEqual(saved["tasks"][1]["status"], "done")
                done = Runner(recovered_store, backend=model).drive(run, retry=failure == "save")
                writer_count = 2 if actor == "writer" else 1
                reviewer_count = 2 if (failure, actor) == ("save", "reviewer") else 1
                self.assertEqual(visits, [("writer", [])] * writer_count + [("reviewer", ["N1"])] * reviewer_count)
                self.assertEqual([(n["id"], n["received"]) for n in done["worker_notices"]],
                                 [("N1", True), ("N2", False)])
                self.assertEqual(done["phase"], "done")
