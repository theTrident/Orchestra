"""Old evidence stays retrievable without being resent on every lead turn."""
import json
from pathlib import Path
import tempfile
import unittest

from orchestra_core.demo import Demo, GOAL, action
from orchestra_core.engine import Runner
from orchestra_core.history import lead_history, recall
from orchestra_core.store import Store, WorkflowError
from orchestra_core.watch import inspection


class History(unittest.TestCase):
    def test_late_assignment_recalls_exact_result_without_repeating_old_evidence(self):
        with tempfile.TemporaryDirectory() as folder:
            store = Store(Path(folder) / "runs")
            run = store.create(GOAL, folder, "demo")
            runner = Runner(store)
            runner.drive(run)
            state = runner.drive(run, answer=("Q1", "1"))
            original = state["tasks"][0]
            detail = "row-001 with independent measurement\n" * 700
            original["result"]["evidence"] = [detail]
            original["acceptance"] = [dict(criterion="Missing verification", files=[], decisions=[])]
            store.save(state)
            case = self

            class Later(Demo):
                def turn(self, role, thread, ctx, notify):
                    case.assertEqual(role, "lead")
                    case.assertEqual(thread, state["lead"]["thread"])
                    if "recalled" not in ctx:
                        case.assertLess(len(json.dumps(ctx)), len(detail) // 2)
                        case.assertIn(original["result"]["summary"], json.dumps(ctx))
                        return dict(action("recall", "Check the original receipt"), references=["T1", "A1"])
                    case.assertIn("not_run", ctx["recalled_evidence_review"]["T1"][0])
                    case.assertEqual(ctx["recalled"]["T1"], original)
                    case.assertEqual(ctx["recalled"]["A1"]["conclusion"], state["result"])
                    return action("finish", "Verified the original receipt.")

            saved = Runner(store, backend=Later()).drive(run, followup="Explain the original receipt.")
            self.assertEqual(saved["result"], "Verified the original receipt.")
            before = store.directory(run).joinpath("state.json").read_bytes()
            text = inspection(store, run, "/evidence T1 A1 Q1", active=False)
            self.assertEqual(json.loads(text)["Q1"], saved["questions"][0])
            self.assertEqual(json.loads(text)["T1"]["result"]["evidence"], [detail])
            self.assertEqual(store.directory(run).joinpath("state.json").read_bytes(), before)
            with self.assertRaises(WorkflowError):
                recall(saved, ["T1", "T1"])
            with self.assertRaises(WorkflowError):
                recall(saved, ["../../outside"])

    def test_large_previous_conclusions_have_lossless_assignment_references(self):
        text = "long receipt " * 2000
        state = dict(goals=[text, "current task"], events=[
            dict(kind="finish", text=text), dict(kind="followup", text="current task")], tasks=[])
        self.assertLess(len(json.dumps(lead_history(state))), len(text) // 4)
        self.assertEqual(recall(state, ["A1"])["A1"], dict(goal=text, conclusion=text))
