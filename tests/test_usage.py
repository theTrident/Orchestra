"""Coverage and attribution of provider measurements across persisted turns."""
import json
import tempfile
import unittest
from pathlib import Path

from orchestra_core.demo import action
from orchestra_core.engine import Runner
from orchestra_core.store import Store
from orchestra_core.usage import record_usage, usage_report, usage_text
from orchestra_core.watch import inspection


class Usage(unittest.TestCase):
    def setUp(self):
        self.state = {}

    def codex(self, tokens, resumed=True, worker=False):
        record_usage(self.state, "lead", "codex", worker,
                     dict(prompt_bytes=60, resumed=resumed, tokens=tokens))

    def test_legacy_resume_and_counter_reset_establish_new_baselines(self):
        self.codex(dict(input_tokens=900, output_tokens=80))
        self.codex(dict(input_tokens=950, output_tokens=90))
        self.codex(dict(input_tokens=25, output_tokens=5))
        self.codex(dict(input_tokens=55, output_tokens=11))
        total = usage_report(self.state)["total"]
        self.assertEqual((total["turns"], total["reported_turns"]), (4, 2))
        self.assertEqual((total["input_tokens"], total["output_tokens"]), (80, 16))
        self.assertEqual(total["prompt_bytes"], 240)
        self.assertIsNone(total["cached_input_tokens"])

    def test_invalid_samples_do_not_leak_payloads_or_charge_the_following_turn(self):
        for bad in (None, [], {}, dict(input_tokens=True, output_tokens=9),
                    dict(input_tokens=0, output_tokens=0), dict(input_tokens=9, output_tokens=-1)):
            self.codex(bad)
        self.codex(dict(input_tokens=100, output_tokens=1, details="private data"))
        total = usage_report(self.state)["total"]
        self.assertEqual(total["reported_turns"], 0)
        self.assertIsNone(total["input_tokens"])
        self.assertNotIn("private data", json.dumps(self.state))

    def test_worker_named_lead_has_its_own_counters(self):
        self.codex(dict(input_tokens=30, output_tokens=12, cached_input_tokens=1), resumed=False)
        self.codex(dict(input_tokens=50, output_tokens=21), resumed=False, worker=True)
        self.codex(dict(input_tokens=80, output_tokens=42), worker=True)
        report = usage_report(self.state)
        self.assertEqual([a["role"] for a in report["actors"]], ["lead", "worker"])
        self.assertEqual(report["total"]["input_tokens"], 110)
        self.assertIsNone(report["total"]["cached_input_tokens"])

    def test_usage_inspection_only_reads_saved_state(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = Store(Path(tmp) / "runs")
            run = store.create("Private assignment", tmp, "codex")
            self.state = store.read(run)
            self.assertIn("No provider calls", usage_text(self.state))
            self.codex(dict(input_tokens=40, output_tokens=10), resumed=False)
            store.save(self.state)
            self.assertEqual(inspection(store, run, "/usage", active=True), usage_text(self.state))
            self.assertEqual(store.read(run), self.state)
            self.assertNotIn("Private assignment", usage_text(self.state))

    def test_retry_does_not_charge_an_interrupted_call_to_the_next_turn(self):
        class Resumed:
            def turn(self, role, thread, ctx, notify):
                notify("usage", dict(prompt_bytes=60, resumed=True, tokens=dict(input_tokens=200, output_tokens=40)))
                return action("finish", "Done")

        with tempfile.TemporaryDirectory() as tmp:
            store = Store(Path(tmp) / "runs")
            for status, expected in (("running", 100), ("error", 200)):
                run = store.create("Resume lead", tmp, "codex")
                self.state = store.read(run)
                self.state["lead"].update(status=status, thread="lead-session")
                self.codex(dict(input_tokens=100, output_tokens=10), resumed=False)
                self.codex(dict(input_tokens=30, output_tokens=5), resumed=False, worker=True)
                store.save(self.state)
                final = Runner(store, backend=Resumed()).drive(run, retry=True)
                lead, worker = usage_report(final)["actors"]
                self.assertEqual(lead["input_tokens"], expected)
                self.assertEqual(lead["reported_turns"], 1 if status == "running" else 2)
                self.assertEqual(final["usage"]["worker:lead"]["last"]["input_tokens"], 30)
                self.assertEqual(worker["input_tokens"], 30)
