"""Operator approval bounds unfinished worker turns across restarts and peer exchanges."""
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from orchestra_core.coordination import commit_jobs
from orchestra_core.demo import action, job, result
from orchestra_core.engine import Runner
from orchestra_core.evidence import review_issues
from orchestra_core.handoff import handoff_report
from orchestra_core.protocol import validate_lead
from orchestra_core.store import Store, WorkflowError
from test_coordination import Model


class WorkerTurnLimit(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.workspace = Path(temp.name)
        self.store = Store(self.workspace / "records")

    def new_run(self):
        return self.store.create("Inspect the fictional order", self.workspace, "fixture")

    def test_cancelled_recheck_preserves_the_last_delivery_for_followups(self):
        run = self.new_run()
        steps = iter(("Count", "Compare", "Confirm"))
        peer_deliveries = []

        class Audit:
            def turn(self, role, thread, ctx, notify):
                if role == "worker":
                    if "peer_request" in ctx:
                        peer_deliveries.append(ctx["peer_request"]["own_delivery"])
                        return result("Count confirmed")
                    if ctx["task_id"] == "T3":
                        return dict(outcome="checkpoint", peer="", summary=next(steps), evidence=[])
                    if ctx["task_id"] == "T4" and not ctx["peer_replies"]:
                        return dict(outcome="ask_peer", peer="count", summary="Confirm the count", evidence=[])
                    return result("Checked")
                if not ctx["tasks"]:
                    return action("delegate", "Inspect", [job("count", "Count"), job("audit", "Audit", "@count")])
                if len(ctx["goals"]) == 1:
                    return action("delegate", "Recount", [dict(job("count", "Compare totals"), recheck="T1")])
                if len(ctx["tasks"]) == 2:
                    return action("delegate", "Audit again", [dict(job("audit", "Check totals"), recheck="T2")])
                return action("finish", "Audited")

        runner = Runner(self.store, backend=Audit())
        self.assertEqual(runner.drive(run)["rework_hold"]["task_id"], "T3")
        stopped = runner.drive(run, answer=("Q1", "1"))
        self.assertEqual(review_issues(stopped, ["T1", "T2"]), {})
        self.assertNotIn("Superseded by T3", handoff_report(stopped))
        done = runner.drive(run, followup="Check the original audit")
        self.assertEqual(done["tasks"][3]["inputs"], ["T2", "T1"])
        self.assertEqual(done["peer_requests"][0]["target_task"], "T1")
        self.assertEqual(peer_deliveries, [stopped["tasks"][0]["result"]])
        self.assertEqual(done["phase"], "done")

        # Older drivers could persist this dependency before stalling on T3.
        pending = dict(done["tasks"][3], status="ready", result=None, inputs=["T2", "T3"])
        saved = dict(stopped, goals=done["goals"], phase="workers", result=None, tasks=[*stopped["tasks"], pending])
        self.store.save(saved)
        resumed = runner.drive(run, retry=True)
        self.assertEqual(resumed["tasks"][3]["inputs"], ["T2", "T1"])
        self.assertEqual(resumed["tasks"][2], stopped["tasks"][2])
        self.assertEqual(resumed["phase"], "done")

    def test_peer_with_only_cancelled_work_gets_no_new_turn(self):
        run = self.new_run()
        calls = []

        class Audit:
            def turn(self, role, thread, ctx, notify):
                if role == "lead":
                    if len(ctx["goals"]) == 1:
                        return action("delegate", "Count", [job("count", "Count items")])
                    if not ctx["tasks"]:
                        return action("delegate", "Review", [job("audit", "Review items")])
                    return action("finish", "Review returned to lead")
                calls.append(ctx["task_id"])
                if ctx["worker"] == "count":
                    return dict(outcome="checkpoint", peer="", summary=f"Row {len(calls)}", evidence=[])
                return dict(outcome="ask_peer", peer="count", summary="Which unit?", evidence=["12"])

        runner = Runner(self.store, backend=Audit())
        runner.drive(run)
        runner.drive(run, answer=("Q1", "1"))
        done = runner.drive(run, followup="Review the order")
        self.assertEqual(calls, ["T1", "T1", "T1", "T2"])
        self.assertFalse(done.get("peer_requests"))
        reply = done["tasks"][-1]["result"]
        self.assertEqual(reply["outcome"], "needs_input")
        self.assertEqual(reply["evidence"], ["12"])

    def test_changing_checkpoints_and_peer_questions_need_one_approval_per_extra_turn(self):
        for outcome in ("checkpoint", "ask_peer"):
            with self.subTest(outcome=outcome):
                run = self.new_run()
                jobs = [job("inspect", "Review"), job("source", "Supply facts"), job("ship", "Ship", "@inspect")]
                turns = []

                def work(ctx):
                    if ctx["worker"] != "inspect":
                        return result("Facts supplied")
                    turns.append(ctx["task_id"])
                    self.assertLessEqual(len(turns), 4)
                    return dict(outcome=outcome, peer="source" if outcome == "ask_peer" else "",
                                summary=f"Inspect group {len(turns)}", evidence=[])

                model = Model(jobs, work)
                def drive(**kwargs):
                    return Runner(self.store, backend=model).drive(run, **kwargs)

                held = drive()
                self.assertEqual(held["rework_hold"]["task_id"], "T1")
                self.assertEqual(len(turns), 3)
                self.assertEqual(drive(), held)
                self.assertEqual(sum(e["kind"] == "peer_work" for e in held["events"]), 3 if outcome == "ask_peer" else 0)
                held = drive(answer=("Q1", "2"))
                self.assertEqual(held["rework_hold"]["task_id"], "T1")
                self.assertEqual(len(turns), 4)
                stopped = drive(answer=("Q2", "1"))
                self.assertEqual([t["status"] for t in stopped["tasks"]], ["cancelled", "done", "cancelled"])
                self.assertEqual(stopped["acceptance_status"], "incomplete")

                class Followup(Model):
                    def turn(self, role, thread, ctx, notify):
                        if role == "lead" and not any(t["assignment"] == len(ctx["goals"]) for t in ctx["tasks"]):
                            return action("delegate", "Inspect another order", [job("source", "Inspect new records")])
                        return super().turn(role, thread, ctx, notify)
                model = Followup(jobs, work)
                model.threads = {name: actor["thread"] for name, actor in stopped["workers"].items()}
                model.threads["lead"] = stopped["lead"]["thread"]
                done = drive(followup="Inspect the new order")
                self.assertEqual(done["phase"], "done")
                self.assertEqual(done["tasks"][-1]["status"], "done")

    def test_one_permission_does_not_refresh_another_exhausted_worker(self):
        run = self.new_run()
        jobs = [job(name, "Inspect order") for name in ("first", "second")]
        state = self.store.read(run)
        commit_jobs(state, validate_lead(action("delegate", "Inspect parts", jobs), state))
        state["phase"] = "workers"
        state["events"].extend(dict(kind="work", task=tid) for _ in range(3) for tid in ("T1", "T2"))
        state["events"].append(dict(kind="decision", rework_approved=True, affected=["T3"]))
        self.store.save(state)
        visits = []
        model = Model(jobs, lambda ctx: visits.append(ctx["task_id"]) or result("Finished"))
        runner = Runner(self.store, backend=model)
        self.assertEqual(runner.drive(run)["rework_hold"]["task_id"], "T1")
        self.assertEqual(visits, [])
        self.assertEqual(runner.drive(run, answer=("Q1", "2"))["rework_hold"]["task_id"], "T2")
        self.assertEqual(visits, ["T1"])
        self.assertEqual(runner.drive(run, answer=("Q2", "2"))["phase"], "done")
        self.assertEqual(visits, ["T1", "T2"])

    def test_pause_drains_inflight_work_and_keeps_a_worker_error_visible(self):
        for fails in (False, True):
            with self.subTest(fails=fails):
                run = self.new_run()
                other_running, release, ready = (threading.Event() for _ in range(3))
                visits = []
                jobs = [job("loop", "Inspect"), job("other", "Compare"), job("later", "Publish", "@other")]
                def work(ctx):
                    if ctx["worker"] == "other":
                        other_running.set()
                        self.assertTrue(release.wait(5))
                        if fails:
                            raise WorkflowError("Comparison interrupted")
                        return result("Compared")
                    self.assertEqual(ctx["worker"], "loop")
                    self.assertTrue(other_running.wait(5))
                    visits.append(ctx["task_id"])
                    return dict(outcome="checkpoint", peer="", summary=f"Group {len(visits)}", evidence=[])
                def report(event):
                    if event["kind"] == "checkpoint" and len(visits) == 3:
                        ready.set()
                runner = Runner(self.store, report, Model(jobs, work))
                with ThreadPoolExecutor(max_workers=1) as pool:
                    future = pool.submit(runner.drive, run)
                    try:
                        self.assertTrue(ready.wait(5))
                        self.assertFalse(future.done())
                    finally:
                        release.set()
                    if fails:
                        with self.assertRaisesRegex(WorkflowError, "Comparison interrupted"):
                            future.result(5)
                        self.assertNotIn("rework_hold", self.store.read(run))
                    else:
                        self.assertEqual(future.result(5)["rework_hold"]["task_id"], "T1")
                self.assertEqual(len(visits), 3)
