"""Scheduling contracts for partial deliveries, live changes and persistent teams."""
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from io import StringIO
from pathlib import Path
from unittest.mock import patch

from orchestra_core.coordination import commit_jobs, delivery_input
from orchestra_core.demo import action, job, result
from orchestra_core.engine import Runner
from orchestra_core.protocol import validate_lead
from orchestra_core.store import Store, WorkflowError
from orchestra_core.watch import inspect_worker, worker_view


class Model:
    def __init__(self, jobs, worker, review=None):
        self.jobs, self.worker, self.review = jobs, worker, review
        self.threads = {}

    def turn(self, role, thread, ctx, notify):
        name = ctx.get("worker", "lead")
        if thread != self.threads.get(name):
            raise AssertionError("The actor did not resume its own thread")
        self.threads[name] = "fixture-" + name
        notify("thread", self.threads[name])
        if role != "lead":
            return self.worker(ctx)
        if "live_review" in ctx:
            return self.review(ctx)
        if ctx["tasks"] or len(ctx["goals"]) > 1:
            return action("finish", ctx["goals"][-1])
        return action("delegate", "Schedule the order", self.jobs)


class Coordination(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.store = Store(Path(temp.name)/"records")
        self.run_id = self.store.create("Review the order", temp.name, "fixture", team_size=2)

    def test_resource_wait_is_visible_from_a_separate_snapshot_and_clears_on_release(self):
        writing, release = threading.Event(), threading.Event()
        jobs = [dict(job("build", "Produce output"), resources={"read": [], "write": ["build"]}),
                dict(job("check", "Check current output"), resources={"read": ["build/data"], "write": []})]

        def work(ctx):
            if ctx["worker"] == "build":
                writing.set()
                self.assertTrue(release.wait(5))
            return result("Verified")

        with ThreadPoolExecutor(max_workers=1) as pool:
            drive = pool.submit(Runner(self.store, backend=Model(jobs, work)).drive, self.run_id)
            try:
                self.assertTrue(writing.wait(5))
                snapshot = Store(self.store.root).read(self.run_id)
                self.assertRegex(worker_view(snapshot, "T2"), r"waiting for T1 \(build\) to release build \(\d+:\d\d\)")
            finally:
                release.set()
            self.assertNotIn("dispatch_waits", drive.result(timeout=5))

    def test_sibling_dependency_can_point_forward_and_preserves_evidence(self):
        jobs = [job("check", "Verify the total", "@price"), job("price", "Compute the total")]
        def work(ctx):
            if ctx["worker"] == "price":
                return result("Thirty cards", "3 x 10")
            self.assertEqual([i["result"]["evidence"] for i in ctx["inputs"]], [["3 x 10"]])
            return result("Verified")
        s = Runner(self.store, backend=Model(jobs, work)).drive(self.run_id)
        self.assertEqual(s["tasks"][0]["inputs"], ["T2"])
        self.assertEqual([e["task"] for e in s["events"] if e["kind"] == "delivered"], ["T2", "T1"])

    def test_dispatch_waits_are_saved_with_the_turn_that_starts(self):
        jobs = [job("writer", "Prepare the report"), job("review", "Check the report", "@writer")]
        starts = []

        def report(event):
            if event["kind"] == "work":
                saved = self.store.read(self.run_id)
                self.assertEqual(saved["events"][-1], event)
                starts.append((event["task"], saved.get("dispatch_waits", {})))

        runner = Runner(self.store, report, Model(jobs, lambda ctx: result("Verified")))
        with patch.object(self.store, "save", wraps=self.store.save) as saves:
            state = runner.drive(self.run_id)
        self.assertEqual(saves.call_count, len(state["events"]))
        self.assertEqual([tid for tid, waits in starts], ["T1", "T2"])
        self.assertEqual(starts[0][1]["T2"]["reason"], "waiting for T1")
        self.assertEqual(starts[1][1], {})

    def test_live_note_supersedes_inflight_plan_and_fixed_size_can_exceed_default(self):
        count = 5
        run_id = self.store.create("Count the pallets", self.store.root.parent, "fixture", team_size=count)
        planning, release = threading.Event(), threading.Event()
        working = threading.Barrier(count, timeout=6)
        jobs = [job(f"counter-{i}", "Count a pallet") for i in range(count)]
        def worker(ctx):
            working.wait()
            return result("Count recorded")
        class Planning(Model):
            def turn(model, role, thread, ctx, notify):
                if role == "lead" and not ctx["tasks"]:
                    if not ctx["operator_updates"]:
                        planning.set()
                        self.assertTrue(release.wait(6))
                        return action("ask", "Stale question?")
                    if not ctx.get("plan_feedback"):
                        return action("delegate", "Undersized roster", jobs[:1])
                return super().turn(role, thread, ctx, notify)
        run = Runner(self.store, backend=Planning(jobs, worker))
        with ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(run.drive, run_id)
            try:
                self.assertTrue(planning.wait(5))
                run.submit("Include every pallet")
            finally:
                release.set()
            s = future.result(timeout=10)
        self.assertEqual(len(s["workers"]), count)
        self.assertEqual(s["questions"], [])
        self.assertTrue(s["operator_messages"][0]["reviewed"])

    def test_two_workers_exchange_partial_evidence_while_both_have_unfinished_work(self):
        meet = threading.Barrier(2, timeout=6)
        jobs = [job("red", "Check red packs"), job("blue", "Check blue packs")]
        def work(ctx):
            who = ctx["worker"]
            other = "blue" if who == "red" else "red"
            if "peer_request" in ctx:
                self.assertIsNone(ctx["peer_request"]["own_delivery"])
                return result(who + " counted", who + " evidence")
            if ctx["peer_replies"]:
                answer, = ctx["peer_replies"]
                self.assertEqual(answer["result"]["evidence"], [other + " evidence"])
                meet.wait()
                return result(who + " verified", answer["result"]["summary"])
            if not ctx["checkpoint"]:
                return dict(outcome="checkpoint", peer="", summary=who + " inventory", evidence=["partial count"])
            meet.wait()
            return dict(outcome="ask_peer", peer=other, summary="What is your count?", evidence=["partial count"])
        s = Runner(self.store, backend=Model(jobs, work)).drive(self.run_id)
        self.assertEqual(s["phase"], "done")
        self.assertEqual(len(s["peer_requests"]), 2)
        kinds = [e["kind"] for e in s["events"]]
        self.assertLess(max(i for i,k in enumerate(kinds) if k=="peer_reply"), kinds.index("delivered"))
        self.assertIn("Reply", worker_view(s, "red"))

    def test_mid_turn_update_rechecks_an_existing_worker_and_runs_queued_tasks_fifo(self):
        source_started, checking = threading.Event(), threading.Event()
        release_source, release_check, applied, recheck, progress_read = (threading.Event() for _ in range(5))
        jobs = [job("check", "Verify offers"), job("source", "Find the quote")]
        def work(ctx):
            if ctx["worker"] == "source":
                source_started.set()
                self.assertTrue(release_source.wait(6))
                return result("Quote confirmed", "24 cards")
            if ctx["constraints"]:
                self.assertEqual(ctx["inputs"][0]["result"]["evidence"], ["24 cards"])
                self.assertEqual(ctx["checkpoint"]["summary"], "Provisional count")
                return result("Verified against source")
            checking.set()
            self.assertTrue(release_check.wait(6))
            return result("Provisional count")
        def review(ctx):
            if ctx["operator_updates"] == ["How is the order going?"]:
                current = next(t for t in ctx["live_review"] if t["worker"] == "check")
                self.assertEqual(current["checkpoint"], "Provisional count")
                return action("adjust", "The check is waiting for its source")
            self.assertIn("Use the supplier quote", ctx["operator_updates"])
            return action("adjust", "Require the supplier quote", [job("check", "Use the supplier quote", "@source")])
        def report(e):
            if e["kind"] == "adjusted": applied.set()
            if e["kind"] == "recheck": recheck.set()
            if e["kind"] == "adjusted" and not e.get("affected"): progress_read.set()
        run = Runner(self.store, report, Model(jobs, work, review))
        with ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(run.drive, self.run_id)
            try:
                self.assertTrue(source_started.wait(5) and checking.wait(5))
                run.submit("Use the supplier quote")
                run.submit("/next Second order")
                run.submit("/next Third order")
                self.assertTrue(applied.wait(5))
                release_check.set()
                self.assertTrue(recheck.wait(5))
                run.submit("How is the order going?")
                self.assertTrue(progress_read.wait(5))
                saved = self.store.read(self.run_id)
                self.assertIsNone(saved["tasks"][0]["result"])
                self.assertEqual(saved["tasks"][0]["revision"], 1)
                self.assertEqual(saved["queued_tasks"], ["Second order", "Third order"])
            finally:
                release_check.set()
                release_source.set()
            s = future.result(timeout=8)
        self.assertEqual(s["goals"], ["Review the order", "Second order", "Third order"])
        self.assertEqual(s["queued_tasks"], [])
        self.assertTrue(s["operator_messages"][0]["reviewed"])
        self.assertEqual(s["tasks"][0]["result"]["summary"], "Verified against source")

    def test_requesting_a_delivery_reuses_the_record_across_ordering_and_retry(self):
        for ordering in ("already done", "still running", "retry producer"):
            with self.subTest(ordering=ordering):
                rid = self.store.create("Compare fictional receipts", self.store.root.parent, "fixture", team_size=2)
                requested, published = threading.Event(), threading.Event()
                calls = []
                def report(event):
                    if event["kind"] == "use_delivery":
                        requested.set()
                    if event["kind"] == "delivered" and event["actor"] == "source":
                        published.set()
                def work(ctx):
                    self.assertNotIn("peer_request", ctx)
                    name = ctx["worker"]
                    calls.append(name)
                    if name == "source":
                        if ordering != "already done":
                            self.assertTrue(requested.wait(5))
                        if ordering == "retry producer" and calls.count("source") == 1:
                            raise WorkflowError("Fixture interruption")
                        return result("Right verified", "right receipt")
                    if ctx["checkpoint"]:
                        self.assertEqual(ctx["checkpoint"]["evidence"], ["left receipt"])
                        self.assertEqual(ctx["inputs"][0]["result"]["evidence"], ["right receipt"])
                        return result("Both verified", "left receipt", "right receipt")
                    if ordering == "already done":
                        self.assertTrue(published.wait(5))
                    return dict(outcome="use_delivery", peer="source", summary="Need the right receipt", evidence=["left receipt"])
                model = Model([job("audit", "Combine the evidence"), job("source", "Verify right")], work)
                if ordering == "retry producer":
                    with self.assertRaisesRegex(WorkflowError, "Fixture interruption"):
                        Runner(self.store, report, model).drive(rid)
                    pending = self.store.read(rid)
                    self.assertIn("waiting for T2", worker_view(pending, "audit"))
                    self.assertIn("Need the right receipt", worker_view(pending, checkpoints=True))
                state = Runner(self.store, report, model).drive(rid, retry=ordering == "retry producer")
                self.assertEqual(state["tasks"][0]["inputs"], ["T2"])
                self.assertEqual(state["tasks"][0]["result"]["evidence"], ["left receipt", "right receipt"])
                self.assertEqual(calls.count("audit"), 2)
                self.assertEqual(calls.count("source"), 1 + (ordering == "retry producer"))
                self.assertFalse(state.get("peer_requests"))

    def test_circular_delivery_request_returns_partial_evidence_to_the_lead(self):
        jobs = [job("audit", "Check left"), job("source", "Check right", "@audit")]
        def work(ctx):
            if ctx["worker"] == "audit":
                return dict(outcome="use_delivery", peer="source", summary="Need right", evidence=["left"])
            blocked = ctx["inputs"][0]["result"]
            self.assertEqual((blocked["outcome"], blocked["evidence"]), ("needs_input", ["left"]))
            self.assertIn("Circular", blocked["summary"])
            self.assertIn("Need right (requested from source)", blocked["summary"])
            return result("Right checked")
        state = Runner(self.store, backend=Model(jobs, work)).drive(self.run_id)
        self.assertEqual(state["tasks"][0]["inputs"], [])
        self.assertEqual(state["phase"], "done")

    def test_cycles_and_roster_violations_leave_the_original_plan_intact(self):
        s = self.store.read(self.run_id)
        base = deepcopy(s)
        with self.assertRaisesRegex(WorkflowError, "Solo"):
            validate_lead(action("delegate", "Plan", [job("a","A")]), {**s, "team_size": 0})
        for jobs in ([job("a","A","@b"), job("b","B","@a")], [job("a","A")],
                     [job("a","A"), job("b","B","@missing")]):
            with self.assertRaises(WorkflowError):
                validate_lead(action("delegate","Plan",jobs), s)
        self.assertEqual(s, base)
        commit_jobs(s, validate_lead(action("delegate","Plan",[job("a","A"),job("b","B","@a")]), s))
        repeated = action("adjust", "Same work", [job("b", "B", "@a")])
        self.assertEqual(validate_lead(repeated, s, live=True), {})
        new_constraint = action("adjust", "Check units", [job("b", "Verify units", "@a")])
        commit_jobs(s, validate_lead(new_constraint, s, live=True))
        self.assertEqual(validate_lead(new_constraint, s, live=True), {})
        self.assertEqual(s["tasks"][1]["revision"], 1)
        run = Runner(self.store)
        run.state = s
        before = deepcopy(s)
        with self.assertRaisesRegex(WorkflowError, "Circular"):
            run.submit("/after a b")
        self.assertEqual(s, before)
        s["tasks"][0].update(status="done", result=result("Earlier quote"))
        planned = validate_lead(action("adjust","Review source",[job("a","Check packaging")]), s, live=True)
        commit_jobs(s, planned)
        self.assertEqual(s["tasks"][0]["result"]["summary"], "Earlier quote")
        self.assertEqual(s["tasks"][1]["inputs"], ["T3"])
        self.assertEqual(s["tasks"][2]["supersedes"], "T1")

    def test_first_dispatch_uses_every_configured_worker(self):
        run = self.store.create("Review the order", self.store.root.parent, "codex",
                                worker_backends={"writer": "codex", "reviewer": "agy"})
        state = self.store.read(run)
        writer = job("writer", "Draft the order")
        alternate = action("delegate", "Choose reviewers", [writer, job("auditor", "Review")])
        with self.assertRaisesRegex(WorkflowError, "configured workers"):
            validate_lead(alternate, state)
        with self.assertRaisesRegex(WorkflowError, "exactly 2 workers"):
            validate_lead(action("delegate", "Draft the order", [writer]), state)
        self.assertEqual(state["workers"], {})
        self.assertEqual(state["tasks"], [])
        # A size-only team leaves naming the workers to the lead.
        self.assertEqual(len(validate_lead(alternate, self.store.read(self.run_id))), 2)

    def test_retry_recovers_peer_request_without_repeating_a_completed_delivery(self):
        attempts = []
        def work(ctx):
            if "peer_request" in ctx:
                attempts.append(ctx["peer_request"]["id"])
                if len(attempts) == 1:
                    self.assertNotIn("recovery", ctx)
                    first.submit("/next Check the next order")
                    raise WorkflowError("Interrupted peer response")
                self.assertEqual(ctx["recovery"]["turn_id"], ctx["peer_request"]["id"])
                self.assertEqual(ctx["task_id"], "T1")
                return result("Eight blue cards", "8")
            self.assertNotIn("recovery", ctx)
            if ctx["worker"] == "blue": return result("Counted blue cards", "8")
            if ctx["peer_replies"]: return result("Checked together")
            return dict(outcome="ask_peer", peer="blue", summary="How many blue cards?", evidence=["red count"])
        model = Model([job("blue","Count"),job("red","Verify","@blue")], work)
        first = Runner(self.store, backend=model)
        with self.assertRaisesRegex(WorkflowError, "Interrupted peer"):
            first.drive(self.run_id)
        before = self.store.read(self.run_id)
        lifecycle = [e for e in before["events"] if e.get("request") == "P1"]
        self.assertEqual([e["kind"] for e in lifecycle], ["peer_ask", "peer_work", "error"])
        self.assertEqual(lifecycle[-1]["task"], "P1")
        for selector in ("T1", "T2", "blue", "red"):
            output = StringIO()
            inspect_worker(self.store, self.run_id, selector, stream=output)
            self.assertIn("blue is answering P1", output.getvalue())
            self.assertIn("error  P1: Interrupted peer response", output.getvalue())
        # Saved peer failures from earlier versions contain only the request ID in task.
        for field in ("request", "recipient"):
            del lifecycle[-1][field]
        self.store.save(before)
        for selector in ("T2", "red"):
            output = StringIO()
            inspect_worker(self.store, self.run_id, selector, stream=output)
            self.assertIn("error  P1: Interrupted peer response", output.getvalue())
        with self.assertRaisesRegex(WorkflowError, "retry"):
            Runner(self.store, backend=model).drive(self.run_id)
        s = Runner(self.store, backend=model).drive(self.run_id, retry=True)
        self.assertEqual(s["phase"], "done")
        self.assertEqual(attempts, ["P1", "P1"])
        self.assertEqual(s["tasks"][0], before["tasks"][0])
        self.assertEqual(s["goals"], ["Review the order", "Check the next order"])

    def test_recheck_recalls_downstream_findings_then_dispatches_a_valid_pair(self):
        case = self
        class Model:
            def turn(self, role, thread, ctx, notify):
                if role == "worker":
                    return result("Observed " + ctx["task_id"])
                if not ctx["tasks"]:
                    return action("delegate", "Prepare the first order",
                                  [job("build", "Count cards"), job("audit", "Audit count", "@build")])
                if len(ctx["tasks"]) == 2:
                    if "plan_feedback" not in ctx:
                        return action("delegate", "Revise using the old audit",
                                      [dict(job("build", "Revise count", "T2"), recheck="T1")])
                    case.assertRegex(ctx["plan_feedback"], r"T3 cannot use T2.*relies on T1.*Recall")
                    if "recalled" not in ctx:
                        return dict(action("recall", "Read the old audit"), references=["T2"])
                    case.assertEqual(ctx["recalled"]["T2"]["result"]["summary"], "Observed T2")
                    return action("delegate", "Recount and audit the revised order",
                                  [dict(job("build", "Recount"), recheck="T1"),
                                   dict(job("audit", "Inspect the revised count", "@build"), recheck="T2")])
                return action("finish", "Revised order audited")
        state = Runner(self.store, backend=Model()).drive(self.run_id)
        self.assertEqual(state["result"], "Revised order audited")
        self.assertEqual([t["inputs"] for t in state["tasks"]], [[], ["T1"], ["T1"], ["T2", "T3"]])
        self.assertEqual(sum(e["kind"] == "work" for e in state["events"]), 4)

    def test_recheck_traces_peer_inputs_across_versions_and_excludes_history_links(self):
        state = self.store.read(self.run_id)
        state.pop("team_size")
        def delivered(tid, name, inputs, **fields):
            return dict(id=tid, worker=name, instruction="Review order", status="done", inputs=inputs, **fields)
        state["tasks"] = [delivered("T1", "build", []), delivered("T2", "audit", []),
                          delivered("T3", "relay", ["T2"]), delivered("T4", "build", ["T1"], supersedes="T1"),
                          delivered("T5", "audit", ["T2"], supersedes="T2")]
        state["peer_requests"] = [dict(status="done", requester="T2", target_task="T1", source_revision=0)]
        def plan(worker, source, **fields):
            return validate_lead(action("delegate", "Recount the inventory",
                                        [dict(job(worker, "Check order", source), **fields)]), state)
        with self.assertRaisesRegex(WorkflowError, r"T6 cannot use T3.*relies on T1"):
            plan("build", "T3", recheck="T4")
        # Older records without a source revision are historical observations.
        old_peer = state["peer_requests"][0]
        del old_peer["source_revision"]
        self.assertIn("T3", plan("build", "T3", recheck="T4")["T6"]["inputs"])
        old_peer["source_revision"] = 0
        self.assertEqual(plan("archive", "T3")["T6"]["inputs"], ["T3"])
        planned = plan("build", "T5", recheck="T4")
        self.assertEqual(planned["T6"]["inputs"], ["T4", "T5"])
        commit_jobs(state, planned)
        with self.assertRaisesRegex(WorkflowError, r"T6 cannot use T3"):
            delivery_input(state, state["tasks"][-1], "relay")

    def test_rechecking_worker_cannot_request_its_own_stale_downstream_as_a_peer(self):
        case = self
        class Model:
            def turn(self, role, thread, ctx, notify):
                if role == "worker":
                    if ctx["task_id"] == "T3":
                        return dict(outcome="ask_peer", peer="audit", summary="Read the old audit", evidence=["32 cards"])
                    return result("Checked order")
                if not ctx["tasks"]:
                    return action("delegate", "Prepare and audit",
                                  [job("build", "Count"), job("audit", "Check", "@build")])
                if len(ctx["tasks"]) == 2:
                    return action("delegate", "Inspect revised count", [dict(job("build", "Recount"), recheck="T1")])
                if len(ctx["tasks"]) == 3:
                    reply = ctx["tasks"][-1]["result"]
                    case.assertEqual((reply["outcome"], reply["evidence"]), ("needs_input", ["32 cards"]))
                    case.assertRegex(reply["summary"], r"T3 cannot use T2.*relies on T1")
                    return action("delegate", "Check the current count", [dict(job("audit", "Recheck"), recheck="T2")])
                return action("finish", "Order reviewed")
        state = Runner(self.store, backend=Model()).drive(self.run_id)
        self.assertEqual(state["result"], "Order reviewed")
        self.assertFalse(state.get("peer_requests"))
