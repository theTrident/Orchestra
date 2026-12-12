"""Limit repeated automatic work using dispatch and decision receipts."""
import json
import os
import tempfile
import unittest
from contextlib import redirect_stdout
from copy import deepcopy
from io import StringIO
from pathlib import Path
from unittest.mock import patch

from orchestra_core.cli import interact, main
from orchestra_core.demo import action, job as assignment, result
from orchestra_core.engine import Runner
from orchestra_core.rework import rework_reason
from orchestra_core.store import Store, WorkflowError


def job(tid, name="audit", instruction="Inspect ledger", **fields):
    return dict(id=tid, worker=name, instruction=instruction, status="done", inputs=[], **fields)


class Rework(unittest.TestCase):
    def setUp(self):
        self.state = dict(goals=["Audit orders"], tasks=[], events=[])

    def dispatch(self, task, kind="delegate", **details):
        self.state["tasks"].append(task)
        self.state["events"].append(dict(kind=kind, affected=[task["id"]], **details))

    def reason(self, task, **kwargs):
        return rework_reason(self.state, {task["id"]: dict(task, status="ready")}, **kwargs)

    def test_live_recheck_counts_once_even_with_repeated_constraint_changes(self):
        self.dispatch(job("T1"))
        self.dispatch(job("T2", supersedes="T1"), kind="adjusted", evidence_repair=True)
        for _ in range(4):
            self.state["events"].append(dict(kind="adjusted", affected=["T2"]))
        self.assertIn("recheck T2", self.reason(job("T3", supersedes="T2")))
        next_job = job("T3", "ship", "Prepare shipment")
        self.assertIsNone(self.reason(next_job))
        self.assertIn("unresolved", self.reason(next_job, outstanding=True))
        for n in range(3, 6):
            self.dispatch(job(f"T{n}", "pack", f"Pack box {n}"), kind="adjusted")
        self.assertIn("5 worker batches", self.reason(job("T6", "ship", "Ship boxes")))

    def test_one_automatic_recheck_per_lineage_and_decision(self):
        self.dispatch(job("T1"))
        first = job("T2", supersedes="T1", constraints=["Investigate rounding"])
        self.assertIsNone(self.reason(first))
        self.dispatch(first)
        # A retry, live revision, or lead note is not a new spending decision.
        for kind in ("retry", "adjusted", "operator"):
            self.state["events"].append(dict(kind=kind))
        second = job("T3", supersedes="T2", constraints=["Try a different check"])
        self.assertIn("already completed recheck T2", self.reason(second))
        self.state["events"].append(dict(kind="decision", question="Q1"))
        self.assertIsNone(self.reason(second))
        # An approved proposal is dispatched directly by the answer.
        self.dispatch(second, kind="decision", question="Q2", rework_approved=True)
        self.assertIn("already completed recheck T3", self.reason(job("T4", supersedes="T3")))
        self.state["goals"].append("Audit a new order")
        self.state["events"].append(dict(kind="followup"))
        self.assertIsNone(self.reason(job("T4", supersedes="T3", assignment=2)))

    def test_exact_repeat_preserves_input_versions_and_case_sensitive_instructions(self):
        original = job("T1", resources={"read": ["ledger", "orders"], "write": []},
                       acceptance=[dict(criterion="Totals", files=["ledger"], decisions=[])])
        original["inputs"] = ["T0"]
        self.dispatch(original)
        repeat = dict(original, id="T2", instruction="  Inspect   ledger ", worker="review",
                      resources={"read": ["orders", "ledger"], "write": []})
        prior = deepcopy(self.state)
        self.assertIn("completed T1", self.reason(repeat))
        self.assertEqual(self.state, prior)
        for change in (dict(inputs=["T9"]), dict(resources={"write": ["ledger"]}), dict(acceptance=[]),
                       dict(instruction="Inspect Ledger"), dict(constraints=["Check tax separately"])):
            self.assertIsNone(self.reason(dict(repeat, **change)))
        self.assertIsNone(self.reason(original))
        self.dispatch(job("T2", instruction="Review"))
        self.assertIn("completed T2", self.reason(job("T3", instruction="Review")))
        self.assertIsNone(self.reason(job("T3", "design", "Review")))

    def test_only_consecutive_completed_evidence_repairs_count(self):
        self.dispatch(job("T1"), evidence_repair=True)
        candidate = job("T2", "build", "Rebuild with the revised reader")
        self.state["events"].append(dict(kind="decision", rework_approved=True, rework_task="T1"))
        self.assertIsNone(self.reason(candidate))
        self.assertIn("unresolved", self.reason(candidate, outstanding=True))
        self.dispatch(job("T3", "format", "Clean up the report"))
        self.assertIsNone(self.reason(candidate, outstanding=True))
        self.dispatch(job("T4", "format", "Check the report"), kind="decision", rework_approved=True, evidence_repair=True)
        self.assertIn("T4", self.reason(candidate, outstanding=True))

    def test_approving_another_worker_preserves_an_unrelated_completed_recheck(self):
        self.dispatch(job("T1"))
        self.dispatch(job("T2", supersedes="T1"))
        self.dispatch(job("T3", "format", "Revise the table"), kind="decision", rework_approved=True)
        self.assertIn("recheck T2", self.reason(job("T4", supersedes="T2")))

    def test_sixth_batch_requires_approval_even_with_new_roles_and_prompts(self):
        parallel = [job(f"T{n}", f"count{n}", f"Inspect aisle {n}") for n in range(1, 7)]
        self.state["tasks"].extend(parallel)
        self.state["events"].append(dict(kind="delegate", affected=[t["id"] for t in parallel]))
        for n in range(7, 11):
            task = job(f"T{n}", f"clerk{n}", f"Price order {n}")
            self.assertIsNone(self.reason(task))
            self.dispatch(task)
            self.state["events"].append(dict(kind="adjusted", affected=[]))
        another = job("T11", "packer", "Measure the carton")
        self.assertIn("5 worker batches", self.reason(another))
        self.dispatch(another, kind="decision", rework_approved=True)
        last = job("T12", "courier", "Compute the route")
        self.assertIn("6 worker batches", self.reason(last))
        self.state["events"].append(dict(kind="decision", question="Q2"))
        self.assertIsNone(self.reason(last))

    def test_old_or_unconfirmed_dispatches_do_not_start_a_rework_window(self):
        self.dispatch(job("T1"))
        candidate = job("T2")
        del self.state["events"][0]["affected"]
        self.assertIsNone(self.reason(candidate))
        self.state["events"][0]["affected"] = ["T1"]
        self.state["tasks"][0]["status"] = "error"
        self.assertIsNone(self.reason(candidate))

    def test_saved_proposal_runs_once_and_stops_without_starting_queued_work(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "runs"
            run = Store(root).create("Audit this order", tmp, "codex", team_size=1)
            calls = []
            class Auditor:
                def turn(self, role, thread, ctx, notify):
                    assert ctx["decisions"] == [], "A call allowance must not change the order requirements"
                    notify("thread", role)
                    number = len(ctx["goals"])
                    if role == "worker":
                        calls.append((ctx["task_id"], tuple(ctx["constraints"])))
                        return result("Inspected the ledger")
                    calls.append(("lead", number))
                    completed = [t for t in ctx["tasks"] if t["assignment"] == number]
                    if not completed:
                        return action("delegate", "Read the ledger", [assignment("audit", "Inspect ledger")])
                    if number == 2:
                        return action("finish", "Second order audited")
                    latest = completed[-1]["id"]
                    return action("delegate", "Inspect the total again",
                                  [dict(assignment("audit", "Recount after " + latest), recheck=latest)])

            def drive(**options):
                return Runner(Store(root), backend=Auditor()).drive(run, **options)

            held = drive()
            self.assertEqual(held["phase"], "waiting")
            self.assertEqual([t["id"] for t in held["tasks"]], ["T1", "T2"])
            self.assertEqual(held["rework_hold"]["proposal"]["jobs"][0]["recheck"], "T2")
            self.assertEqual(calls, [("lead", 1), ("T1", ()), ("lead", 1), ("T2", ("Recount after T1",)), ("lead", 1)])
            before = list(calls)
            with patch.dict(os.environ, ORCHESTRA_HOME=str(root)), patch(
                    "orchestra_core.engine.Codex", side_effect=AssertionError("A paused run must not start a provider")):
                output = StringIO()
                with redirect_stdout(output):
                    self.assertEqual(main(["status", run, "--json"]), 0)
                self.assertEqual(json.loads(output.getvalue()), held)
                with redirect_stdout(StringIO()):
                    self.assertEqual(main(["resume", run, "--batch"]), 0)
            self.assertEqual(drive(), held)
            queued = drive(command="/next Audit the next order")
            self.assertEqual(queued["queued_tasks"], ["Audit the next order"])
            for options in (dict(answer=("Q1", "maybe")), dict(command="/lead Keep going"),
                            dict(answer=("Q1", "2"), remember="Always approve")):
                with self.assertRaises(WorkflowError):
                    drive(**options)
                self.assertEqual(Store(root).read(run), queued)
            self.assertEqual(calls, before)

            held_again = drive(answer=("Q1", "2"))
            self.assertEqual(calls[len(before):], [("T3", ("Recount after T1", "Recount after T2")), ("lead", 1)])
            self.assertEqual([t["id"] for t in held_again["tasks"]], ["T1", "T2", "T3"])
            self.assertEqual(held_again["phase"], "waiting")
            self.assertEqual(held_again["questions"][-1]["id"], "Q2")
            self.assertEqual(held_again["rework_hold"]["proposal"]["jobs"][0]["recheck"], "T3")
            before = list(calls)
            # A terminal still showing Q1 must show Q2 before accepting another decision.
            with patch("orchestra_core.cli.read_line", side_effect=["1", "/quit"]), redirect_stdout(StringIO()) as out:
                interact(drive, Store(root), queued, None)
            self.assertIn("Q2", out.getvalue())
            self.assertEqual(Store(root).read(run), held_again)
            with self.assertRaises(WorkflowError):
                drive(answer=("Q1", "2"))
            self.assertEqual(Store(root).read(run), held_again)
            stopped = drive(answer=("Q2", "1"))
            self.assertEqual((stopped["phase"], stopped["acceptance_status"]), ("done", "incomplete"))
            self.assertEqual(stopped["queued_tasks"], ["Audit the next order"])
            self.assertEqual(stopped["goals"], ["Audit this order"])
            self.assertNotIn("rework_hold", stopped)
            with self.assertRaises(WorkflowError):
                drive(answer=("Q2", "2"))
            self.assertEqual(calls, before)

            final = drive()
            self.assertEqual(final["result"], "Second order audited")
            self.assertEqual(final["goals"], ["Audit this order", "Audit the next order"])
            self.assertEqual(calls[len(before):], [("lead", 2), ("T4", ()), ("lead", 2)])
