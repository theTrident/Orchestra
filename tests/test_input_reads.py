"""Large deliveries stay on disk until a dependent worker requests their evidence."""
import json
from pathlib import Path
import tempfile
import unittest

from orchestra_core.demo import action, job, result
from orchestra_core.engine import Runner
from orchestra_core.history import INPUT_EVIDENCE_BYTES, defer_evidence
from orchestra_core.protocol import validate_worker
from orchestra_core.store import Store, WorkflowError


DETAIL = 'é"\\' * 6000


def request(*refs):
    return dict(outcome="read_inputs", summary="Check the selected receipts", peer="", evidence=[], references=list(refs))


class InputReads(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.store = Store(Path(temp.name) / "records")
        self.run = self.store.create("Review both receipts", temp.name, "fixture")

    def test_only_large_complete_inputs_are_deferred(self):
        small = "x" * (INPUT_EVIDENCE_BYTES - 4)
        deliveries = [result("Exact fit", small), result("Large", small + "x"),
                      result("Question", DETAIL, outcome="needs_input"), result("Requested", DETAIL)]
        inputs = [dict(id=f"T{i+1}", result=reply, verification=[dict(outcome="pass")])
                  for i, reply in enumerate(deliveries)]
        ctx = dict(inputs=inputs)
        self.assertEqual(defer_evidence(ctx, ["T4"]), ("T2",))
        self.assertEqual(ctx["available_evidence"], {"T2": 1})
        self.assertNotIn("evidence", inputs[1]["result"])
        self.assertEqual(inputs[1]["result"]["summary"], "Large")
        self.assertEqual(inputs[1]["verification"], [dict(outcome="pass")])
        self.assertEqual(deliveries[1]["evidence"], [small + "x"])
        for i in (0, 2, 3):
            self.assertEqual(inputs[i]["result"], deliveries[i])

    def test_only_offered_ids_can_be_requested_without_other_outputs(self):
        validate_worker(request("T1", "T2"), ("T1", "T2"))
        for reply in (request(), request("T1", "T1"), request("T9"), request("A1"), request("../other"),
                      dict(request("T1"), evidence=["Partial"]), dict(request("T1"), peer="other"),
                      dict(request("T1"), notices=[dict(recipient="other", text="Note")]),
                      dict(result("Complete"), references=["T1"])):
            with self.subTest(reply=reply), self.assertRaises(WorkflowError):
                validate_worker(reply, ("T1", "T2"))
        with self.assertRaises(WorkflowError):
            validate_worker(request("T1"))

    def test_selective_read_survives_restart_without_acknowledging_notice(self):
        case = self
        visits = []

        class Model:
            def cancel(self):
                pass

            def turn(self, role, thread, ctx, notify):
                if role == "lead":
                    if ctx["tasks"]:
                        return action("finish", "Checked")
                    return action("delegate", "Collect receipts",
                                  [job("one", "Count"), job("two", "Count"), job("qa", "Check", "@one", "@two")])
                name = ctx["worker"]
                visits.append(name)
                if name == "one":
                    return dict(result("First", DETAIL), notices=[dict(recipient="qa", text="Check count")])
                if name == "two":
                    return result("Second", DETAIL)
                case.assertEqual(ctx["notices"][0]["text"], "Check count")
                if not thread:
                    notify("thread", "qa-turn")
                    case.assertEqual(ctx["available_evidence"], {"T1": 1, "T2": 1})
                    case.assertNotIn(DETAIL, json.dumps(ctx, ensure_ascii=False))
                    return request("T2")
                case.assertEqual(thread, "qa-turn")
                case.assertEqual(ctx["available_evidence"], {"T1": 1})
                case.assertNotIn("evidence", ctx["inputs"][0]["result"])
                case.assertEqual(ctx["inputs"][1]["result"]["evidence"], [DETAIL])
                return result("Checked")

        def interrupt(event):
            if event["kind"] == "read_inputs":
                raise OSError("Stop after recording the request")

        with self.assertRaisesRegex(WorkflowError, "Stop after"):
            Runner(self.store, interrupt, Model()).drive(self.run)
        before = self.store.read(self.run)
        self.assertFalse(before["worker_notices"][0]["received"])
        self.assertEqual(before["tasks"][-1]["status"], "ready")
        after = Runner(Store(self.store.root), backend=Model()).drive(self.run)
        self.assertEqual(after["result"], "Checked")
        self.assertTrue(after["worker_notices"][0]["received"])
        self.assertCountEqual(visits, ["one", "two", "qa", "qa"])
        self.assertEqual(after["tasks"][0]["result"]["evidence"], [DETAIL])
        self.assertNotIn("input_request", after["tasks"][-1])

    def test_acceptance_owner_gets_evidence_in_full(self):
        case = self

        class Model:
            def turn(self, role, thread, ctx, notify):
                if role == "lead":
                    if ctx["tasks"]:
                        return action("finish", "Verified")
                    check = dict(criterion="Count", files=[], decisions=[])
                    return action("delegate", "Count", [job("one", "Count"),
                                  dict(job("qa", "Verify", "@one"), acceptance=[check])])
                if ctx["worker"] == "one":
                    return result("Counted", DETAIL)
                case.assertNotIn("available_evidence", ctx)
                case.assertEqual(ctx["inputs"][0]["result"]["evidence"], [DETAIL])
                return dict(result("Checked"), checks=[dict(criterion="Count", observation="Read", outcome="pass")])

        self.assertEqual(Runner(self.store, backend=Model()).drive(self.run)["result"], "Verified")
