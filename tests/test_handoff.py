"""Exercise the handoff on persisted teams, revisions, and older snapshots."""
import copy
import tempfile
import unittest
from pathlib import Path

from orchestra_core.demo import GOAL, result
from orchestra_core.engine import Runner
from orchestra_core.handoff import handoff_report
from orchestra_core.store import Store


class Handoff(unittest.TestCase):
    def test_lead_permission_notice_reaches_the_saved_handoff(self):
        class RestrictedTurn:
            def turn(self, role, thread, context, notify):
                notify("permission", "One optional tool was denied.")
                return dict(action="finish", message="Completed the arithmetic.", jobs=[], options=[], recommendation="")

        with tempfile.TemporaryDirectory() as root:
            store = Store(Path(root) / "state")
            run = store.create("Add two numbers", root, "agy")
            Runner(store, backend=RestrictedTurn()).drive(run)
            report = handoff_report(store.read(run))
            self.assertIn("Permission notice", report)
            self.assertIn("lead: One optional tool was denied.", report)

    def test_reopened_demo_across_assignments(self):
        with tempfile.TemporaryDirectory() as root:
            store = Store(Path(root) / "state")
            run = store.create(GOAL, root, "demo")
            Runner(store).drive(run)
            self.assertIn("Open decision Q1", handoff_report(store.read(run)))
            Runner(store).drive(run, answer=("Q1", "2"), remember="Allow extra seats")
            first = store.read(run)["result"]
            Runner(store).drive(run, followup="125")
            snapshot = store.directory(run) / "state.json"
            original = snapshot.read_bytes()
            state = Store(store.root).read(run)
            report = handoff_report(state)
            self.assertEqual(original, snapshot.read_bytes())
            self.assertIn("Answered decision Q1", report)
            self.assertIn("Allow extra seats", report)
            self.assertIn("Capacity first", report)
            current, earlier = report.split("## Assignment 1")
            self.assertIn("## Assignment 2", current)
            self.assertIn(state["result"], current)
            self.assertIn(first, earlier)
            self.assertIn("Inputs: T1, T2", earlier)
            self.assertIn("Quote A: 80 yuan for 100 seats", earlier)

    def test_revision_checkpoint_peer_request_and_open_decision(self):
        jobs = [
            dict(id="T1", worker="source", status="done", instruction="Check A", inputs=[],
                 result=result("11 units", "count data from row 1")),
            dict(id="T2", worker="source", status="ready", supersedes="T1", revision=1,
                 instruction="Check A", inputs=["T1"], constraints=["Include credit"],
                 checkpoint=result("6 units so far", "one pending entry")),
            dict(id="T3", worker="reviewer", status="ready", instruction="Recount", inputs=["T2"])
        ]
        state = dict(id="abc", workspace="/sample", backend="agy", phase="workers",
                     goals=["Reconcile receipts"], tasks=jobs, questions=[
                         dict(id="Q1", text="Old premise?", superseded=True),
                         dict(id="Q2", text="New premise?", options=["Choice A", "Choice B"],
                              recommendation="Inspect the credit")],
                     queued_tasks=["Read the next batch"],
                     peer_requests=[dict(id="P1", requester="T2", worker="reviewer", target_task="T3",
                                         status="done", question="Check sign?", evidence=["source row"],
                                         result=result("Negative", "counterparty row"))],
                     operator_messages=[dict(id="M1", assignment=1, reviewed=False,
                                             text="Keep piñata\n## displayed as data")])
        before = copy.deepcopy(state)
        report = handoff_report(state)
        self.assertEqual(before, state)
        for fact in ("Superseded by T2", "Replaces T1", "Plan revision 1", "Include credit", "6 units so far",
                     "one pending entry", "T3 · reviewer · waiting for T2", "Peer request P1 to reviewer",
                     "Check sign?", "source row", "Negative", "counterparty row", "Choice B",
                     "Inspect the credit", "Queued assignment 1", "Read the next batch",
                     "Operator update M1 (awaiting review)", "Keep piñata\n    ## displayed as data"):
            with self.subTest(fact=fact):
                self.assertIn(fact, report)
        self.assertLess(report.index("Open decision Q2"), report.index("Superseded decision Q1"))

    def test_minimal_v1_snapshot_and_terminal_text(self):
        state = dict(id="legacy", workspace="/old", backend="codex", phase="done", goals=["Solo"],
                     tasks=[], questions=[], result="\x1b[31mVerified\x1b[0m\n  command\x07")
        report = handoff_report(state)
        self.assertIn("## Assignment 1", report)
        self.assertIn("Verified\n      command", report)
        self.assertNotIn("\x1b", report)
        self.assertNotIn("\x07", report)
