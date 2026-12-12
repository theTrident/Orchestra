"""Old evidence stays retrievable without being resent on every lead turn."""
import json
from pathlib import Path
import tempfile
import unittest

from orchestra_core.backend import _prompt_context
from orchestra_core.demo import Demo, GOAL, action, result
from orchestra_core.engine import Runner
from orchestra_core.history import decisions, lead_history, recall, worker_history
from orchestra_core.store import Store, WorkflowError
from orchestra_core.watch import inspection


class History(unittest.TestCase):
    def test_worker_keeps_relevant_goals_and_all_answers_without_old_choice_lists(self):
        questions = [dict(id=f"Q{i}", text="Which option?", options=["A", "B"], answer="A", assignment=2)
                     for i in range(1, 8)]
        questions[1]["assignment"] = 8
        questions[2]["answer"] = "Use the second option"
        del questions[3]["assignment"]
        questions[6]["kind"] = "rework"
        state = dict(goals=[f"Goal {n}" for n in range(1, 9)], questions=questions)
        sources = [dict(assignment=6, acceptance=[dict(decisions=["Q5"])]),
                   dict(assignment=3, verification=[dict(decisions={"Q6": "A"})])]
        before = json.dumps(state)
        shown = worker_history(state, sources)
        self.assertEqual(shown["current_assignment"], 8)
        self.assertEqual(shown["goals"], ["Goal 7", "Goal 8"])
        self.assertEqual(shown["earlier_goals"], {"A1": "Goal 1", "A3": "Goal 3", "A6": "Goal 6"})
        self.assertEqual(shown["decisions"][0], dict(id="Q1", question="Which option?", answer="A"))
        self.assertEqual(shown["decisions"][1:], decisions(state)[1:])
        self.assertEqual(len(shown["decisions"]), 6)
        self.assertEqual(json.dumps(state), before)

    def test_conclusion_ids_survive_missing_history_and_repeated_goals(self):
        state = dict(goals=["Count", "Count", "Check"], tasks=[], events=[
            dict(kind="followup"), dict(kind="finish", text="Twelve"), dict(kind="followup")])
        shown = _prompt_context(dict(workspace=".", **lead_history(state)))
        self.assertEqual(shown["previous_results"], [dict(id="A2", result="Twelve")])
        self.assertEqual(shown["goals"], state["goals"])
        self.assertEqual(shown["current_assignment"], 3)
        self.assertEqual(recall(state, ["A1"])["A1"], dict(goal="Count", conclusion=None))
        with self.assertRaisesRegex(WorkflowError, "Unknown"):
            recall(state, ["A3"])

    def test_lead_history_bounds_complete_old_assignments_and_preserves_live_inputs(self):
        text = 'é"\\' * 320
        state = dict(goals=[], tasks=[], events=[])
        for n in range(1, 81):
            if n > 1:
                state["events"].append(dict(kind="followup"))
            state["goals"].append(f"Release {n} " + text)
            if n < 80:
                state["events"].append(dict(kind="finish", text=text))
            for part in (1, 2):
                state["tasks"].append(dict(id=f"T{n*2+part-2}", assignment=n, worker=f"worker{part}",
                                           instruction=text, status="done", result=result(text, "x" * 40000)))
        context = dict(workspace=".", decisions=[dict(id="Q1", answer="Approved")], **lead_history(state))
        before = json.dumps(context)
        shown = _prompt_context(context)
        first = 81 - len(shown["goals"])
        self.assertGreater(first, 1)
        self.assertLess(first, 80)
        self.assertEqual(shown["current_assignment"], 80)
        self.assertEqual(shown["goals"], context["goals"][first-1:])
        self.assertEqual(shown["tasks"], context["tasks"][2*(first-1):])
        self.assertEqual(shown["previous_results"], context["previous_results"][first-1:])
        self.assertEqual(shown["decisions"], context["decisions"])
        old = [shown["goals"][:-1], shown["previous_results"], shown["tasks"][:-2]]
        self.assertLessEqual(sum(len(json.dumps(items, ensure_ascii=False).encode()) for items in old), 32 * 1024)
        self.assertEqual(json.dumps(context), before)
        worker = dict(worker="writer", workspace=".", goals=state["goals"], inputs=[state["tasks"][0]])
        self.assertEqual(_prompt_context(worker), worker)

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
                    case.assertEqual(ctx["recalled"]["A1"]["deliveries"]["T1"], original["worker"])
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

    def test_hidden_assignment_without_a_conclusion_still_identifies_its_deliveries(self):
        with tempfile.TemporaryDirectory() as folder:
            store = Store(Path(folder) / "runs")
            run = store.create(GOAL, folder, "demo")
            state = store.read(run)
            state.update(phase="done", result="Closed")
            state["tasks"] = [dict(id=f"T{n}", worker="writer", instruction="x" * 320,
                                   status="done", result=result("y" * 320, f"Receipt {n}"))
                              for n in range(1, 61)]
            expected = state["tasks"][0]
            store.save(state)
            case = self

            class Reader(Demo):
                def turn(self, role, thread, ctx, notify):
                    shown = _prompt_context(ctx)
                    case.assertEqual(shown["goals"], ["Check the first delivery"])
                    case.assertEqual(shown["tasks"], [])
                    if "recalled" not in shown:
                        return dict(action("recall", "Find the delivery"), references=["A1"])
                    if "A1" in shown["recalled"]:
                        record = shown["recalled"]["A1"]
                        case.assertEqual(record["goal"], GOAL)
                        case.assertIsNone(record["conclusion"])
                        case.assertEqual(record["deliveries"]["T1"], "writer")
                        return dict(action("recall", "Read the delivery"), references=["T1"])
                    case.assertEqual(shown["recalled"]["T1"], expected)
                    return action("finish", "Found the receipt")

            saved = Runner(store, backend=Reader()).drive(run, followup="Check the first delivery")
            self.assertEqual(saved["result"], "Found the receipt")

    def test_large_previous_conclusions_have_lossless_assignment_references(self):
        text = "long receipt " * 2000
        state = dict(goals=[text, "current task"], events=[
            dict(kind="finish", text=text), dict(kind="followup", text="current task")], tasks=[])
        self.assertLess(len(json.dumps(lead_history(state))), len(text) // 4)
        self.assertEqual(recall(state, ["A1"])["A1"], dict(goal=text, conclusion=text))
