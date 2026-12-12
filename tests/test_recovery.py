import copy
import json
import tempfile
import threading
import unittest
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from unittest.mock import patch

from orchestra_core.cli import interact
from orchestra_core.demo import Demo, GOAL, action, job, result
from orchestra_core.engine import Runner
from orchestra_core.protocol import validate_lead, validate_worker
from orchestra_core.store import Store, WorkflowError


class Recovery(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.store = Store(Path(self.temp.name) / "state")
        self.run = self.store.create(GOAL, self.temp.name, "demo")

    def drive(self, **options):
        return Runner(self.store).drive(self.run, **options)

    def test_commands_from_an_old_prompt_do_not_replace_the_next_question_or_start_work(self):
        first = self.drive()
        for answer, command in (("not sure", "/after Teal Orange"), ("not sure", "/lead 125"),
                                ("1", "/lead 125"), ("1", "/next 125")):
            with self.subTest(answer=answer, command=command):
                self.store.save(first)
                current = self.drive(answer=("Q1", answer))
                output = StringIO()
                with patch("orchestra_core.cli.read_line", side_effect=[command, "/quit"]), redirect_stdout(output):
                    interact(self.drive, self.store, first, None)
                self.assertEqual(self.store.read(self.run), current)
                self.assertIn("Another terminal", output.getvalue())

    def test_old_next_command_cannot_retry_or_queue_after_another_driver_fails(self):
        first = self.drive()
        with patch.object(Runner, "_open_backend", side_effect=WorkflowError("Provider unavailable")):
            with self.assertRaisesRegex(WorkflowError, "Provider unavailable"):
                self.drive(answer=("Q1", "1"))
        failed = self.store.read(self.run)
        with (patch("orchestra_core.cli.read_line", side_effect=["/next 125", "/quit"]),
              redirect_stdout(StringIO()), self.assertRaisesRegex(WorkflowError, "Another terminal")):
            interact(self.drive, self.store, first, None)
        self.assertEqual(self.store.read(self.run), failed)

    def test_wait_and_resume_never_dispatch_again(self):
        waiting = self.drive()
        self.assertEqual([e["affected"] for e in waiting["events"] if e["kind"] == "delegate"], [["T1", "T2", "T3"]])
        self.assertEqual(waiting["tasks"][2]["inputs"], ["T1", "T2"])
        self.assertEqual(self.drive(), waiting)
        old_threads = copy.deepcopy(waiting["workers"])
        done = self.drive(answer=("Q1", "budget"))
        self.assertEqual(done["workers"], old_threads)
        self.assertEqual(self.drive(), done)
        self.assertIn("Teal", done["result"])

    def test_previously_staged_demo_resumes_after_each_pair_of_quotes(self):
        class Legacy(Demo):
            def turn(self, role, thread, ctx, notify):
                reply = super().turn(role, thread, ctx, notify)
                if role == "lead":
                    current = [t for t in ctx["tasks"] if t["assignment"] == len(ctx["goals"])]
                    if not current:
                        reply["jobs"] = reply["jobs"][:2]
                    elif len(current) == 2:
                        raise WorkflowError("Interrupted after the two quotes")
                return reply
        for update in ({}, {"followup": "Check both venues for 125 guests."}):
            with self.assertRaisesRegex(WorkflowError, "after the two quotes"):
                Runner(self.store, backend=Legacy()).drive(self.run, **update)
            saved = self.store.read(self.run)
            resumed = self.drive(retry=True)
            self.assertEqual(resumed["tasks"][:-1], saved["tasks"])
            self.assertEqual(resumed["tasks"][-1]["inputs"], [t["id"] for t in saved["tasks"][-2:]])
            if update:
                self.assertEqual(resumed["workers"], saved["workers"])
                self.assertIn("Teal Hall is short by 25 seats", resumed["result"])
                self.assertIn("Orange Hall has 15 spare seats", resumed["result"])
            else:
                self.assertEqual(resumed["phase"], "waiting")
                self.assertIn("Orange Hall", self.drive(answer=("Q1", "2"))["result"])

    def test_saved_two_worker_demo_stages_the_shared_analyst(self):
        self.run = self.store.create(GOAL, self.temp.name, "demo", team_size=2)
        waiting = self.drive()
        self.assertEqual([e["affected"] for e in waiting["events"] if e["kind"] == "delegate"], [["T1", "T2"], ["T3"]])
        self.drive(answer=("Q1", "1"))
        final = self.drive(followup="Check both venues for 125 guests.")
        self.assertEqual(final["workers"], waiting["workers"])
        self.assertEqual(final["tasks"][-1]["inputs"], ["T5", "T6"])
        self.assertIn("Orange Hall has 15 spare seats", final["result"])

    def test_version_one_can_only_discover_its_own_providers(self):
        agy = self.store.create("Count a fictional shipment", self.temp.name, "agy")
        codex = self.store.create("Check the count", self.temp.name, "codex")
        legacy_ids = {p.parent.name for p in self.store.root.glob("*/state.json")}
        self.assertEqual(legacy_ids, {self.run, codex})
        self.assertEqual({s["id"] for s in self.store.runs()}, legacy_ids | {agy})
        self.assertEqual(self.store.read(agy)["backend"], "agy")
        # Early v2 checkouts wrote agy runs alongside the original snapshots.
        self.store.directory(agy).rename(self.store.root / agy)
        self.assertEqual(self.store.read(agy)["backend"], "agy")

    def test_a_new_worker_cannot_adopt_the_leads_session(self):
        class DuplicateSession(Demo):
            def turn(self, role, thread, context, notify):
                notify("thread", "reused-id")
                if role == "lead":
                    return action("delegate", "Verify the total", [job("count", "Count three trays")])
                return result("Incorrectly accepted")

        backend = DuplicateSession()
        with self.assertRaisesRegex(WorkflowError, "another team member"):
            Runner(self.store, backend=backend).drive(self.run)
        saved = self.store.read(self.run)
        self.assertIsNone(saved["workers"]["count"]["thread"])
        self.assertEqual(saved["tasks"][0]["status"], "error")

    def test_saved_option_and_worker_labels_survive_a_language_change(self):
        saved = self.drive()
        analyst = saved["tasks"][2]["worker"]
        saved["workers"]["archived-analyst"] = saved["workers"].pop(analyst)
        saved["tasks"][2]["worker"] = "archived-analyst"
        saved["questions"][0]["options"] = ["Lower quote", "Larger room"]
        self.store.save(saved)
        done = self.drive(answer=("Q1", "2"))
        self.assertEqual(done["phase"], "done")
        self.assertEqual(done["tasks"][-1]["worker"], "archived-analyst")
        self.assertEqual(done["workers"], saved["workers"])
        self.assertIn("Orange Hall", done["result"])

    def test_stale_answers_and_blank_answers_leave_state_intact(self):
        saved = self.drive()
        for reply in (("Q2", "capacity"), ("Q1", " \n")):
            with self.assertRaises(WorkflowError):
                self.drive(answer=reply)
            self.assertEqual(self.store.read(self.run), saved)
        final = self.drive(answer=("Q1", "capacity"))
        with self.assertRaises(WorkflowError):
            self.drive(answer=("Q1", "budget"))
        self.assertEqual(self.store.read(self.run), final)

    def test_ambiguous_answer_produces_new_question(self):
        self.drive()
        second = self.drive(answer=("Q1", "I need more information"))
        self.assertEqual(second["questions"][-1]["id"], "Q2")
        with self.assertRaises(WorkflowError):
            self.drive(answer=("Q1", "capacity"))
        self.assertIn("Orange", self.drive(answer=("Q2", "capacity"))["result"])

    def test_explicit_preferences_are_workspace_and_backend_scoped(self):
        self.drive()
        self.drive(answer=("Q1", "Capacity first"), remember="Prefer capacity when choosing a venue in this workspace")
        new = self.store.create("New synthetic task", self.temp.name, "demo")
        state = self.store.read(new)
        self.assertEqual(self.store.preferences(state), ["Prefer capacity when choosing a venue in this workspace"])
        self.assertEqual(self.store.preferences({**state, "backend": "codex"}), [])
        self.assertEqual(self.store.preferences({**state, "workspace": "/different"}), [])

    def test_one_time_decision_does_not_become_preference(self):
        self.drive()
        done = self.drive(answer=("Q1", "Choose capacity for this run"))
        self.assertEqual(self.store.preferences(done), [])

    def test_driver_exclusion_allows_snapshot_read(self):
        with self.store.lock(self.run):
            with self.assertRaisesRegex(WorkflowError, "active"):
                self.drive()
            self.assertEqual(self.store.read(self.run)["phase"], "lead")

    def test_parallel_workers_overlap(self):
        barrier = threading.Barrier(2, timeout=5)
        class Parallel(Demo):
            def turn(self, role, thread, ctx, notify):
                if ctx.get("worker") in ("Teal", "Orange"):
                    barrier.wait()
                return super().turn(role, thread, ctx, notify)
        state = Runner(self.store, backend=Parallel()).drive(self.run)
        self.assertEqual(state["phase"], "waiting")

    def test_crashed_worker_turn_is_not_automatically_replayed(self):
        saved = self.drive()
        # Model the exact on-disk snapshot left between running a command and committing its reply.
        task = saved["tasks"][-1]
        task.update(status="running", result=None, revision=2)
        saved.update(phase="workers", questions=[])
        before = [t.copy() for t in saved["tasks"][:-1]]
        self.store.save(saved)
        with self.assertRaisesRegex(WorkflowError, "retry"):
            self.drive()

        def stop_after_retry(event):
            if event["kind"] == "retry":
                raise OSError("Interrupted after saving the retry")

        with self.assertRaisesRegex(WorkflowError, "after saving the retry"):
            Runner(self.store, report=stop_after_retry).drive(self.run, retry=True)
        self.assertEqual(self.store.read(self.run)["tasks"][-1]["status"], "ready")

        turns = []

        class Checkpoint(Demo):
            def turn(self, role, thread, ctx, notify):
                turns.append(ctx)
                if role == "worker" and not ctx["checkpoint"]:
                    return dict(result("Read the saved quotes", outcome="checkpoint"), peer="")
                return super().turn(role, thread, ctx, notify)

        resumed = Runner(self.store, backend=Checkpoint()).drive(self.run)
        recovered, continued, lead = turns
        note = recovered["recovery"]
        self.assertEqual((note["turn_id"], note["task_revision"]), (task["id"], 2))
        self.assertTrue(note["guidance"].strip())
        self.assertEqual([item["id"] for item in recovered["inputs"]], task["inputs"])
        self.assertEqual(continued["checkpoint"]["summary"], "Read the saved quotes")
        self.assertNotIn("recovery", continued)
        self.assertNotIn("recovery", lead)
        self.assertEqual(resumed["tasks"][:-1], before)
        self.assertEqual(resumed["phase"], "waiting")
        self.assertEqual(resumed["workers"], saved["workers"])

    def test_invalid_lead_output_can_retry_same_thread(self):
        class Broken(Demo):
            def turn(self, role, thread, ctx, notify):
                notify("thread", "demo-recover")
                return {"bad": True}
        with self.assertRaisesRegex(WorkflowError, "invalid"):
            Runner(self.store, backend=Broken()).drive(self.run)
        saved = self.store.read(self.run)
        self.assertEqual(saved["lead"], {"thread": "demo-recover", "status": "error"})
        self.assertEqual(saved["tasks"], [])
        self.assertEqual(self.drive(retry=True)["lead"]["thread"], "demo-recover")

    def test_bad_worker_result_preserves_other_deliveries(self):
        class Broken(Demo):
            def worker(self, ctx):
                if ctx["worker"] == "Orange":
                    return {"summary": "incomplete"}
                return super().worker(ctx)
        with self.assertRaisesRegex(WorkflowError, "delivery"):
            Runner(self.store, backend=Broken()).drive(self.run)
        saved = self.store.read(self.run)
        self.assertEqual([t["status"] for t in saved["tasks"]], ["done", "error", "ready"])
        self.assertEqual(saved["tasks"][2]["inputs"], ["T1", "T2"])
        final = self.drive(retry=True)
        self.assertEqual(final["tasks"][0], saved["tasks"][0])

    def test_followup_reuses_main_thread(self):
        self.drive()
        done = self.drive(answer=("Q1", "capacity"))
        class Follow(Demo):
            def turn(self, role, thread, ctx, notify):
                assert thread == done["lead"]["thread"]
                assert ctx["goals"][-1] == "Explain the difference from the previous round"
                assert ctx["goals"][0] == GOAL
                assert ctx["previous_results"] == [{"id": "A1", "result": done["result"]}]
                assert set(ctx["workers"]) == set(done["workers"])
                assert len(ctx["tasks"]) == 4
                assert ctx["decisions"][-1]["answer"] == "capacity"
                return action("finish", "Difference of 30 yuan")
        state = Runner(self.store, backend=Follow()).drive(self.run, followup="Explain the difference from the previous round")
        self.assertEqual(state["result"], "Difference of 30 yuan")

    def test_an_old_terminal_cannot_submit_another_task_over_a_new_assignment(self):
        self.drive()
        self.drive(answer=("Q1", "budget"))
        second = self.drive(followup="Check both venues for 141 guests.", expected_goal_count=1)
        self.assertIn("short by 1 seat.", second["result"])
        with self.assertRaisesRegex(WorkflowError, "Another terminal"):
            self.drive(followup="Check both venues for 70 guests.", expected_goal_count=1)
        with self.assertRaisesRegex(WorkflowError, "guest count"):
            self.drive(followup="An unsupported offline task", expected_goal_count=2)
        self.assertEqual(self.store.read(self.run), second)

    def test_saved_team_can_pick_up_multiple_assignments_from_older_snapshots(self):
        self.drive()
        saved = self.drive(answer=("Q1", "budget"))
        for task in saved["tasks"]:
            del task["assignment"]
        self.store.save(saved)
        previous = saved
        for guests in (1, 100, 140, 999999):
            noun = "guest" if guests == 1 else "guests"
            state = self.drive(followup=f"Check both venues for {guests} {noun}.")
            self.assertEqual(state["workers"], saved["workers"])
            self.assertEqual(state["lead"], saved["lead"])
            self.assertEqual(state["tasks"][:-3], previous["tasks"])
            latest = state["tasks"][-3:]
            dispatch = [e["affected"] for e in state["events"][len(previous["events"]):] if e["kind"] == "delegate"]
            self.assertEqual(dispatch, [[t["id"] for t in latest]])
            self.assertEqual(latest[2]["inputs"], [latest[0]["id"], latest[1]["id"]])
            self.assertEqual([t["assignment"] for t in latest], [len(state["goals"])]*3)
            self.assertIn(f"For {guests} {noun}:", state["result"])
            previous = state

    def test_invalid_workspace_and_run_ids(self):
        with self.assertRaises(WorkflowError):
            self.store.create("goal", Path(self.temp.name)/"missing", "demo")
        with self.assertRaises(WorkflowError):
            self.store.create(" ", self.temp.name, "demo")
        for value in ("../escape", "", "a"*12):
            with self.assertRaises(WorkflowError):
                self.store.read(value)

    def test_model_actions_reject_unmet_deps_duplicate_workers_and_wrong_shapes(self):
        snapshot = self.store.read(self.run)
        snapshot["tasks"] = [{"id":"T1", "status":"done"}, {"id":"T2", "status":"running"}]
        for reply in (action("delegate", "x"), action("ask", "x", [job("a","work")]),
                      action("delegate", "x", [job("a", "x", "T2")]),
                      action("delegate", "x", [job("a", "x", "T1","T1")]),
                      action("delegate", "x", [job("a", "x"), job("a", "y")]),
                      action("delegate", "x", [job("../a", "x")]), {"action":"finish"}):
            with self.subTest(reply=reply), self.assertRaises(WorkflowError):
                validate_lead(reply, snapshot)
        with self.assertRaises(WorkflowError):
            validate_worker(result("  "))
