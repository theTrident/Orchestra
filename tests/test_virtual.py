"""256 independent, deterministic workflows with fan-out, joins, rework and decisions."""
import json
import tempfile
import unittest
from pathlib import Path

from orchestra_core.demo import action, job, result
from orchestra_core.engine import Runner
from orchestra_core.store import Store, WorkflowError


class VirtualOrder:
    def __init__(self, seed):
        self.seed = seed
        self.count = 2 + seed % 5
        self.cheapest_first = seed % 2 == 0
        self.rework = bool(seed & 4)
        self.ask = not bool(seed & 8)
        self.verify = bool(seed & 16)
        self.fail_once = seed % 11 == 0
        self.threads = {}
        self.invocations = {}
        self.received = []

    def cancel(self):
        pass

    def quote(self, i):
        return {"lot": i, "cost": (i * 41 + self.seed * 7) % 173 + 1,
                "units": (i * 19 + self.seed * 13) % 137 + 1}

    def eligible(self):
        return [i for i in range(self.count) if i == 0 or (self.seed + i) % 4]

    def turn(self, role, thread, ctx, notify):
        actor = "lead" if role == "lead" else ctx["worker"]
        key = f"virtual-{self.seed}-{actor}"
        assert thread == (key if actor in self.threads else None)
        self.threads[actor] = key
        notify("thread", key)
        if role == "lead":
            return self.lead(ctx)
        op = ctx["instruction"]
        self.invocations[op] = self.invocations.get(op, 0) + 1
        if op == "quote 1" and self.fail_once:
            self.fail_once = False
            raise WorkflowError("Synthetic service temporarily unavailable")
        if op.startswith(("quote ", "correct ")):
            i = int(op.split()[1])
            if op == "quote 0" and self.rework:
                return result("Quote requires review", "Conflicting record V0", outcome="needs_input")
            if op.startswith("correct"):
                assert ctx["inputs"][0]["result"]["outcome"] == "needs_input"
            return result("Quote verified", json.dumps(self.quote(i)))
        inputs = [json.loads(item["result"]["evidence"][0]) for item in ctx["inputs"]]
        if op == "compare":
            assert [q["lot"] for q in inputs] == list(reversed(self.eligible()))
            self.received = inputs
            return result("Quotes compared", json.dumps({"budget": min(inputs, key=lambda q: q["cost"]),
                                              "capacity": max(inputs, key=lambda q: q["units"])}))
        if op.startswith("select "):
            policy = op.split()[1]
            if self.ask:
                assert ctx["decisions"][-1]["answer"] == policy
            return result("Quote selected", json.dumps(inputs[0][policy]))
        assert op == "verify"
        choice = inputs[0]
        assert choice == self.quote(choice["lot"])
        return result("Verification passed", json.dumps(choice))

    def lead(self, ctx):
        all_tasks = ctx["tasks"]
        if not all_tasks:
            return action("delegate", "Verify quotes in parallel", [job(f"quote-{i}", f"quote {i}") for i in range(self.count)])
        by_op = {t["instruction"]: t for t in all_tasks}
        if self.rework and "correct 0" not in by_op:
            return action("delegate", "The lead requests additional evidence", [job("quote-0", "correct 0", by_op["quote 0"]["id"])])
        if "compare" not in by_op:
            ids = []
            for i in reversed(self.eligible()):
                op = "correct 0" if i == 0 and self.rework else f"quote {i}"
                ids.append(by_op[op]["id"])
            return action("delegate", "Send the eligible suppliers to the analyst", [job("analysis", "compare", *ids)])
        policy = "budget" if self.cheapest_first else "capacity"
        if self.ask and not ctx["decisions"]:
            return action("ask", "Which priority applies to this batch?", options=["budget", "capacity"], recommendation="Choose based on the exhibition requirements.")
        if not any(t["instruction"].startswith("select ") for t in all_tasks):
            return action("delegate", "Have the original session apply the decision", [job("analysis", f"select {policy}", by_op["compare"]["id"])])
        if self.verify and "verify" not in by_op:
            return action("delegate", "Verify the choice independently", [job("review", "verify", all_tasks[-1]["id"])])
        return action("finish", all_tasks[-1]["result"]["evidence"][0])


class VirtualWorkflows(unittest.TestCase):
    def exercise(self, seed):
        model = VirtualOrder(seed)
        with tempfile.TemporaryDirectory() as root:
            store = Store(Path(root) / "state")
            run_id = store.create(f"Synthetic order {seed}", root, "fixture")
            expected_failure = model.fail_once
            if expected_failure:
                with self.assertRaisesRegex(WorkflowError, "temporarily unavailable"):
                    Runner(store, backend=model).drive(run_id)
                with self.assertRaisesRegex(WorkflowError, "retry"):
                    Runner(store, backend=model).drive(run_id)
            state = Runner(store, backend=model).drive(run_id, retry=expected_failure)
            if model.ask:
                self.assertEqual(state["phase"], "waiting")
                self.assertIsNone(state["result"])
                policy = "budget" if model.cheapest_first else "capacity"
                state = Runner(Store(store.root), backend=model).drive(run_id, answer=("Q1", policy))
            self.assertEqual(state["phase"], "done")
            quotes = [model.quote(i) for i in model.eligible()]
            expected = min(quotes, key=lambda x: x["cost"]) if model.cheapest_first else max(quotes, key=lambda x: x["units"])
            self.assertEqual(json.loads(state["result"]), expected)
            self.assertEqual(set(model.threads), {"lead", *state["workers"]})
            self.assertEqual(len(state["questions"]), int(model.ask))
            self.assertEqual(model.invocations["quote 0"], 1)
            self.assertEqual(model.invocations["quote 1"], 1 + int(expected_failure))
            self.assertEqual(len([e for e in state["events"] if e["kind"] == "delivered"]), len(state["tasks"]))
            self.assertTrue(all(t["status"] == "done" for t in state["tasks"]))


def make_test(seed):
    def test(self):
        self.exercise(seed)
    return test


for variant in range(256):
    setattr(VirtualWorkflows, f"test_order_{variant:03}", make_test(variant))
