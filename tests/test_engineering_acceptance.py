"""Self-checks on the fixtures and independent grading logic; no model calls."""
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from engineering import dma, telemetry, native
from engineering.common import prepare_output_directory, read, sha, write
from engineering_cases import integrity, judge, workflow_path


class DmaJudge(unittest.TestCase):
    def test_reference_samples_original_buffer_across_rows(self):
        spec = dict(rows=2, cols=3, lanes=4, src_base=1, dst_base=2, src_stride=4, dst_stride=4)
        image = bytes(range(12))
        self.assertEqual(dma.reference(image, spec), bytes([0, 1, 1, 2, 3, 5, 5, 6, 7, 9, 10, 11]))
        self.assertEqual([(d["src"], d["dst"], d["valid"]) for d in dma.descriptors(spec)],
                         [(1, 2, 3), (5, 6, 3)])

    def test_starting_implementation_fails_both_defect_families(self):
        summary = dma.grade(dma.STARTER, "initial", "compat", 29)
        self.assertGreater(summary["counts"]["descriptor_layout"]["failed"], 0)
        self.assertGreater(summary["counts"]["whole_memory_v2"]["failed"], 0)

    def test_independent_judge_resolves_a_repaired_modules_sibling_import(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            work = root / "workspace"
            shutil.copytree(dma.STARTER, work)
            replay = work / "replay.py"
            replay.write_text(replay.read_text() + "\nfrom planner import build\n")
            actual = judge("dma", root, "initial", "strict", 29)
            self.assertEqual(actual, dma.grade(dma.STARTER, "initial", "strict", 29))

    def test_field_probe_measures_behavior_before_a_release_artifact_exists(self):
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp) / "board"
            shutil.copytree(dma.STARTER, workspace)
            dma.packet(workspace, "compat")
            report = dma.grade(workspace, "field", "compat", 41)
            self.assertGreater(report["counts"]["atomic_dst"]["failed"], 0)
            self.assertNotIn("published_capture", report["counts"])
            self.assertNotIn("regression/replay", report["counts"])

    def test_operator_packet_uses_overlapping_legacy_records(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            dma.packet(root, "strict")
            req = read(root / "capture.json")
            self.assertEqual(req["policy"], "strict")
            self.assertEqual({("valid" in row) for row in req["records"]}, {True, False})
            self.assertNotEqual(dma.reference(bytes.fromhex(req["memory"]), req["spec"]).hex(), req["memory"])


class TelemetryJudge(unittest.TestCase):
    def test_generated_histories_match_sorted_event_replay(self):
        # Resolve by lexicographic keys here. The producer records its expected state before shuffling.
        for seed in (1, 40, 407):
            original, late, expected, corrected = telemetry.generate(seed)
            for events, truth in ((original, expected), (original + late, corrected)):
                restored = {}
                ranks = {}
                for r in events:
                    key = (r["board"], r["op"], r["seed"], r["build"])
                    rank = (r["attempt"], r["kind"] == "finish", r.get("rev", 0))
                    if key not in ranks or rank > ranks[key]:
                        ranks[key] = rank
                        restored[key] = {"attempt": r["attempt"], "status": r.get("status", "incomplete"),
                                         "us": r.get("us")}
                self.assertEqual(restored, truth)
            self.assertNotEqual(expected, corrected)

    def test_rank_threshold_and_unpaired_failures(self):
        latest = {}
        for i in range(20):
            latest["b", "op", i, "base"] = telemetry.result(1, "ok", 100)
            latest["b", "op", i, "new"] = telemetry.result(1, "ok", 108 if i < 19 else 200)
        config = {"min_pairs": 20, "limit_bp": 10800}
        gate = telemetry.expected_report(latest, config, "hold")
        self.assertEqual(gate["groups"][0], dict(board="b", op="op", paired=20, p50_bp=10800,
                                                 p95_bp=10800, verdict="pass"))
        latest["b", "op", 99, "new"] = telemetry.result(3, "wrong")
        self.assertEqual(telemetry.expected_report(latest, config, "warn")["groups"][0]["verdict"], "wrong")

    def test_insufficient_policy_changes_release_without_changing_measurements(self):
        latest = {("b", "op", 8, "new"): telemetry.result(3, "incomplete")}
        settings = {"min_pairs": 1, "limit_bp": 10900}
        hold, warn = [telemetry.expected_report(latest, settings, p) for p in ("hold", "warn")]
        self.assertEqual(hold["groups"], warn["groups"])
        self.assertEqual((hold["release"], warn["release"]), ("hold", "ship"))
        self.assertIsNone(hold["groups"][0]["p95_bp"])

    def test_starter_is_caught_for_both_ingestion_and_statistics(self):
        test = telemetry.grade(telemetry.STARTER, "initial", "hold", 73)["counts"]
        self.assertGreater(test["select/arrival"]["failed"], 0)
        self.assertGreater(test["gate/all/hold"]["failed"], 0)


class Verifier(unittest.TestCase):
    def test_git_ignores_only_output_directories_created_by_the_harness(self):
        with tempfile.TemporaryDirectory() as tmp:
            checkout = Path(tmp)
            subprocess.run(["git", "init", "-q"], cwd=checkout, check=True)
            rules = checkout / ".gitignore"
            rules.write_text("*.cache\n")
            temporary = Path(tempfile.mkdtemp(dir=checkout))
            for directory, allocated in [(checkout, False), (checkout / "new", False), (temporary, True)]:
                prepare_output_directory(directory, temporary=allocated)
                (directory / "transcript.log").touch()
            self.assertEqual(rules.read_text(), "*.cache\n")
            subprocess.run(["git", "add", "."], cwd=checkout, check=True)
            staged = subprocess.check_output(["git", "ls-files"], cwd=checkout, text=True)
            self.assertEqual(staged.splitlines(), [".gitignore", "transcript.log"])

    def test_native_receipt_must_name_a_distinct_child_of_this_worker(self):
        proof = dict(method="thread/list", parent="qa", children=[dict(id="child", parent="qa")])
        self.assertTrue(native.verified(proof, "qa"))
        self.assertFalse(native.verified(proof, "other"))
        self.assertFalse(native.verified({**proof, "children": []}, "qa"))
        self.assertFalse(native.verified({**proof, "children": [dict(id="qa", parent="qa")]}, "qa"))

    def test_altering_protected_input_is_reported(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            workspace = root / "workspace"
            workspace.mkdir()
            path = workspace / "row.json"
            write(path, {"value": 9})
            write(root / "protected.json", {"row.json": sha(path)})
            self.assertEqual(integrity(root)["failures"], 0)
            write(path, {"value": 6})
            self.assertEqual(integrity(root)["failures"], 1)

    def test_finished_text_does_not_prove_handoffs_or_worker_reuse(self):
        roles = ("a", "b", "qa")
        state = dict(tasks=[], workers={}, lead={"thread":"123"}, events=[], questions=[], phase="done")
        result = workflow_path(state, "dma", roles)
        self.assertGreaterEqual(result["failures"], 4)
        self.assertEqual(result["counts"]["accepted_assignment"]["passed"], 1)
        state.update(goals=["Verify a changed artifact"], workspace=".", tasks=[dict(
            id="T1", worker="qa", status="done", inputs=[], acceptance=[dict(criterion="Quantity", files=[], decisions=[])])])
        self.assertEqual(workflow_path(state, "dma", roles)["counts"]["current_evidence"]["failed"], 1)
        state["acceptance_status"] = "incomplete"
        self.assertEqual(workflow_path(state, "dma", roles)["counts"]["accepted_assignment"]["failed"], 1)
