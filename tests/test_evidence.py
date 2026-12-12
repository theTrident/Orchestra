"""Exercise acceptance against changed inputs, persisted handoffs and explicit rechecks."""
import hashlib
import mmap
import os
import random
import subprocess
import tempfile
import threading
import unittest
from pathlib import Path

from orchestra_core.demo import action, job, result
from orchestra_core.engine import Runner
from orchestra_core.handoff import handoff_report
from orchestra_core.protocol import validate_lead
from orchestra_core.evidence import review_issues, snapshot, validate_contract
from orchestra_core.store import Store, WorkflowError


def criterion(label, files=(), decisions=()):
    return dict(criterion=label, files=list(files), decisions=list(decisions))


def checked(summary, criterion, outcome="pass"):
    return dict(result(summary, summary), checks=[dict(criterion=criterion, outcome=outcome, observation=summary)])


class Evidence(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.workspace = self.root / "sample"
        self.workspace.mkdir()
        self.store = Store(self.root / "records")
        self.run_id = self.store.create("Verify a fictional order", self.workspace, "fixture", team_size=2)
        self.data = self.workspace / "order.txt"
        self.data.write_text("12")
        self.contract = criterion("Order matches", ["order.txt"], ["Q1"])

    def test_rebase_and_dirty_inputs_use_the_checked_bytes_and_answer(self):
        def git(*args):
            return subprocess.check_output(["git", "-C", str(self.workspace), *args], text=True).strip()
        git("init", "-q")
        git("add", "order.txt")
        git("-c", "user.name=Fixture", "-c", "user.email=fixture@localhost", "commit", "-qm", "Initial order")
        self.data.write_text("17")
        fixture = self
        class Model:
            def turn(self, role, thread, ctx, notify):
                if role == "worker":
                    if ctx["worker"] == "source":
                        return result("Order supplied")
                    fixture.assertEqual(ctx["acceptance"], [fixture.contract])
                    value = fixture.data.read_text()
                    return checked(f"Read order.txt, found {value} units.", "Order matches")
                if not ctx["decisions"]:
                    return action("ask", "Which unit?", options=["items"])
                if not ctx["tasks"]:
                    return action("delegate", "Check the order", [job("source", "Supply the order"),
                                  dict(job("verify", "Verify quantity", "@source"), acceptance=[fixture.contract])])
                return action("finish", "Order checked.")
        runner = Runner(self.store, backend=Model())
        runner.drive(self.run_id)
        state = runner.drive(self.run_id, answer=("Q1", "items"))
        tid = state["tasks"][1]["id"]
        record, = state["tasks"][1]["verification"]
        self.assertEqual(record["commit"], git("rev-parse", "HEAD"))
        self.assertEqual(record["files"], {"order.txt": hashlib.sha256(b"17").hexdigest()})
        self.assertEqual(record["decisions"], {"Q1": "items"})
        (self.workspace / "unrelated.md").write_text("New note")
        git("add", "unrelated.md")
        git("-c", "user.name=Fixture", "-c", "user.email=fixture@localhost", "commit", "-qm", "Unrelated note")
        self.assertEqual(review_issues(state), {})
        self.data.write_text("18")
        state["questions"][0]["answer"] = "boxes"
        self.assertIn("file order.txt changed", " ".join(review_issues(state)[tid]))
        self.assertIn("decision Q1 changed", " ".join(review_issues(state)[tid]))

    def test_recheck_propagates_to_completed_consumers_and_preserves_the_old_delivery(self):
        fixture = self
        stages = []
        class Model:
            def turn(self, role, thread, ctx, notify):
                if role == "worker":
                    if ctx["worker"] == "source":
                        return result("Revised count" if ctx["inputs"] else "First count")
                    return checked(f"Verified inputs for {ctx['task_id']}", "Order matches")
                tasks = ctx["tasks"]
                if not tasks:
                    return action("delegate", "Build and check",
                                  [job("source", "Count"), dict(job("verify", "Check", "@source"),
                                         acceptance=[criterion("Order matches")])])
                if len(tasks) == 2:
                    return action("delegate", "A late order arrived",
                                  [dict(job("source", "Count the revised order"), recheck="T1")])
                if len(tasks) == 3:
                    stages.append(ctx["evidence_review"])
                    if not ctx.get("plan_feedback"):
                        return action("finish", "Premature conclusion")
                    return action("delegate", "Check the new count", [dict(job("verify", "Recheck it"), recheck="T2")])
                return action("finish", "Revised count verified")
        state = Runner(self.store, backend=Model()).drive(self.run_id)
        self.assertTrue(all("T2" in mapping for mapping in stages))
        self.assertEqual(state["result"], "Revised count verified")
        self.assertEqual([t["inputs"] for t in state["tasks"]], [[], ["T1"], ["T1"], ["T2", "T3"]])
        self.assertEqual(state["tasks"][1]["verification"][0]["observation"], "Verified inputs for T2")
        self.assertEqual(state["tasks"][3]["verification"][0]["observation"], "Verified inputs for T4")
        self.assertIn("Superseded by T4", " ".join(review_issues(state, ["T2"])["T2"]))
        self.assertEqual(review_issues(state), {})

    def test_missing_failed_and_changed_during_turn_cannot_be_reported_as_accepted(self):
        fixture = self
        for mode in ("missing", "fail", "unstable", "unreadable"):
            with self.subTest(mode=mode):
                run = self.store.create("Check one receipt", self.workspace, "fixture", team_size=1)
                if mode == "unreadable":
                    self.data.unlink()
                    self.data.symlink_to(self.root)
                class Model:
                    def turn(self, role, thread, ctx, notify):
                        if role == "worker":
                            if mode == "missing":
                                return result("Done without recording the required check")
                            if mode == "unstable":
                                fixture.data.write_text("99")
                            return checked("Compared the receipt", "Count", "fail" if mode == "fail" else "pass")
                        if not ctx["tasks"]:
                            return action("delegate", "Check the receipt", [dict(job("verify", "Check it"),
                                          acceptance=[criterion("Count", ["order.txt"])])])
                        if not ctx.get("plan_feedback"):
                            return action("finish", "Premature PASS")
                        return action("finish_incomplete", "The receipt still needs checking.")
                state = Runner(self.store, backend=Model()).drive(run)
                self.assertEqual(state["acceptance_status"], "incomplete")
                self.assertTrue(state["result"].startswith("Assignment incomplete."))
                self.assertIn("T1: Count", state["result"])
                self.assertEqual(state["events"][-1]["acceptance_status"], "incomplete")
                if mode == "unreadable":
                    self.assertIn("could not verify file order.txt", state["result"])
                    self.data.unlink()
                    self.data.write_text("17")
                    self.assertTrue(review_issues(state))

    def test_artifact_checks_are_assigned_to_designated_verifier_before_dispatch(self):
        for mode in ("pass", "fail", "intervening_change"):
            with self.subTest(mode=mode):
                case = self
                run = self.store.create("Prepare an order for review", self.workspace, "fixture")
                order = criterion("Release count", ["order.txt"], ["Q1"])
                local = criterion("Unit test result")
                jobs = [dict(job("build", "Write the order"), resources=dict(read=[], write=["order.txt"]),
                             acceptance=[local, order]),
                        job("relay", "Forward the receipt", "@build"),
                        dict(job("review", "Verify quantity and write a report", "@relay"),
                             resources=dict(read=["order.txt"], write=["report.txt"]), verify_outputs_of=["build"])]

                class Model:
                    def turn(self, role, thread, ctx, notify):
                        if role == "lead":
                            if not ctx["decisions"]:
                                return action("ask", "Choose the unit", options=["items"])
                            if not ctx["tasks"]:
                                return action("delegate", "Prepare and verify", jobs)
                            if mode == "pass":
                                return action("finish", "Verified")
                            return action("finish_incomplete", "Count did not match")
                        if ctx["worker"] == "build":
                            case.assertEqual(ctx["acceptance"], [local])
                            case.assertEqual(ctx["output_verifiers"], {"Release count": "T3"})
                            case.data.write_text("25" if mode == "fail" else "24")
                            return checked("Local arithmetic passed", local["criterion"])
                        if ctx["worker"] == "relay":
                            if mode == "intervening_change":
                                case.data.write_text("26")
                            return result("Forwarded the count")
                        case.assertEqual(ctx["acceptance"], [order])
                        observation = "Read " + case.data.read_text()
                        (case.workspace / "report.txt").write_text(observation)
                        return checked(observation, order["criterion"], "fail" if mode == "fail" else "pass")

                runner = Runner(self.store, backend=Model())
                runner.drive(run)
                state = runner.drive(run, answer=("Q1", "items"))
                producer, _, verifier = state["tasks"]
                expected = hashlib.sha256(b"25" if mode == "fail" else b"24").hexdigest()
                self.assertEqual(producer["output_snapshot"], dict(files={"order.txt": expected}, decisions={"Q1": "items"}))
                self.assertEqual(producer["acceptance"], [local, order])
                self.assertEqual([r["criterion"] for r in producer["verification"]], ["Unit test result"])
                self.assertEqual(verifier["verification"][0]["decisions"], {"Q1": "items"})
                self.assertNotIn("unstable", verifier["verification"][0])
                self.assertIn("verified by T3", handoff_report(state))
                if mode == "pass":
                    self.assertEqual(review_issues(state, ["T1", "T3"]), {})
                    self.data.write_text("36")
                else:
                    self.assertEqual(state["acceptance_status"], "incomplete")
                self.assertEqual(set(review_issues(state, ["T1", "T3"])), {"T1", "T3"})
                if mode == "intervening_change":
                    receipt, = verifier["verification"]
                    self.assertEqual(receipt["outcome"], "pass")
                    self.assertNotEqual(receipt["files"], producer["output_snapshot"]["files"])

    def test_shared_verifier_keeps_independent_writer_receipts_separate(self):
        case = self
        parts = ("left", "right")
        checks = {part: criterion("Inspect " + part, [part + ".txt"]) for part in parts}
        jobs = [dict(job(part, "Produce part"), resources=dict(read=[], write=[part + ".txt"]), acceptance=[check])
                for part, check in checks.items()]
        jobs.append(dict(job("inspect", "Verify each part", "@left", "@right"),
                         resources=dict(read=["."], write=[]), verify_outputs_of=list(parts)))
        run = self.store.create("Release both parts", self.workspace, "fixture", team_size=3)

        class Model:
            def turn(self, role, thread, ctx, notify):
                if role == "lead":
                    return action("finish", "Parts verified") if ctx["tasks"] else action("delegate", "Prepare parts", jobs)
                if ctx["worker"] in parts:
                    (case.workspace / (ctx["worker"] + ".txt")).write_text(ctx["worker"])
                    return result("Produced part")
                receipts = []
                for check in ctx["acceptance"]:
                    contents = (case.workspace / check["files"][0]).read_text()
                    receipts.append(dict(criterion=check["criterion"], observation=contents, outcome="pass"))
                return dict(result("Inspected both parts"), checks=receipts)

        state = Runner(self.store, backend=Model()).drive(run)
        self.assertEqual(review_issues(state, ["T1", "T2", "T3"]), {})
        (self.workspace / "right.txt").write_text("right part revised")
        self.assertEqual(set(review_issues(state, ["T1", "T2", "T3"])), {"T2", "T3"})

    def test_verifier_prerequisites_invalidate_the_writer_and_future_consumers(self):
        gauge = self.workspace / "gauge.txt"
        gauge.write_text("12")
        order = criterion("Order matches", ["order.txt"])
        calibration = criterion("Gauge calibrated", ["gauge.txt"])
        sensor = criterion("Sensor inspected", ["sensor.txt"])
        (self.workspace / "sensor.txt").write_text("12")
        digest = hashlib.sha256(b"12").hexdigest()

        def receipt(check):
            return dict(criterion=check["criterion"], outcome="pass", observation="Read 12",
                        decisions={}, files={check["files"][0]: digest})

        def writer(tid, check, verifier):
            return dict(id=tid, status="done", inputs=[], acceptance=[check],
                        output_verifiers={check["criterion"]: verifier},
                        output_snapshot=dict(files=receipt(check)["files"], decisions={}))

        for chain in (False, True):
            for peer in (False, True):
                with self.subTest(chain=chain, peer=peer):
                    state = self.store.read(self.run_id)
                    state["goals"].append("Reuse the checked order")
                    producer = writer("T1", order, "T3")
                    source = dict(id="T2", status="done", inputs=[], acceptance=[calibration],
                                  verification=[receipt(calibration)])
                    verifier = dict(id="T3", status="done", inputs=["T1"], acceptance=[order],
                                    verification=[receipt(order)])
                    future = dict(id="T4", status="done", inputs=["T1"], assignment=2)
                    state["tasks"] = [producer, source, verifier, future]
                    if chain:
                        # The calibration artifact has its own independent reviewer and reference.
                        state["tasks"][1] = writer("T2", sensor, "T6")
                        state["tasks"].extend([dict(source, id="T5"),
                                               dict(verifier, id="T6", inputs=["T2", "T5"],
                                                    acceptance=[sensor], verification=[receipt(sensor)])])
                    if peer:
                        state["peer_requests"] = [dict(id="P1", status="done", requester="T3",
                                                       target_task="T2", source_revision=0)]
                    else:
                        verifier["inputs"].append("T2")
                    gauge.write_text("12")
                    self.assertEqual(review_issues(state), {})
                    gauge.write_text("13")
                    for tid in ("T1", "T4"):
                        self.assertIn("gauge.txt changed", review_issues(state, [tid])[tid][0])
                    self.assertIn("gauge.txt changed", review_issues(state)["T4"][0])
                    if peer:
                        gauge.write_text("12")
                        state["tasks"][1]["revision"] = 1
                        self.assertIn("earlier revision of T2", review_issues(state)["T4"][0])

    def test_live_dispatch_while_verifying_output_does_not_spend_the_first_repair(self):
        run = self.store.create("Verify the order", self.workspace, "fixture")
        adjusted = threading.Event()
        jobs = [dict(job("build", "Write order"), resources=dict(read=[], write=["order.txt"]),
                     acceptance=[criterion("Count", ["order.txt"])]),
                dict(job("inspect", "Inspect count", "@build"), resources=dict(read=["order.txt"], write=[]),
                     verify_outputs_of=["build"])]
        case = self

        class Model:
            def turn(self, role, thread, ctx, notify):
                if role == "lead":
                    if "live_review" in ctx:
                        return action("adjust", "Check delivery", [job("shipping", "Read schedule")])
                    if not ctx["tasks"]:
                        return action("delegate", "Build and inspect", jobs)
                    if len(ctx["tasks"]) == 3:
                        case.assertIn("T2", ctx["evidence_review"])
                        return action("delegate", "Recheck units", [dict(job("inspect", "Check units"), recheck="T2")])
                    return action("finish", "Order verified")
                if ctx["task_id"] == "T2":
                    state = case.store.read(run)
                    case.assertIn("waiting for T2", review_issues(state)["T1"][0])
                    runner.submit("Also check delivery times")
                    case.assertTrue(adjusted.wait(5))
                    return checked("Unexpected unit", "Count", "fail")
                if ctx["task_id"] == "T4":
                    return checked("Units verified", "Count")
                return result("Prepared")

        runner = Runner(self.store, lambda e: adjusted.set() if e["kind"] == "adjusted" else None, backend=Model())
        state = runner.drive(run)
        repairs = [e["affected"] for e in state["events"] if e.get("evidence_repair")]
        self.assertEqual(repairs, [["T4"]])
        self.assertEqual(state["result"], "Order verified")

    def test_live_writer_revision_and_paired_rechecks_use_final_deliveries(self):
        case = self
        adjusted = threading.Event()
        check = criterion("Inspect count", ["order.txt"])
        jobs = [dict(job("build", "Write order"), resources=dict(read=[], write=["order.txt"]), acceptance=[check]),
                dict(job("inspect", "Read order", "@build"), resources=dict(read=["order.txt"], write=[]),
                     verify_outputs_of=["build"])]

        class Model:
            def turn(self, role, thread, ctx, notify):
                if role == "lead":
                    if "live_review" in ctx:
                        return action("adjust", "Use the revised count", [job("build", "Use 24")])
                    if not ctx["tasks"]:
                        return action("delegate", "Build and inspect", jobs)
                    if len(ctx["tasks"]) == 2:
                        return action("delegate", "Produce a second edition",
                                      [dict(job("build", "Produce 36"), recheck="T1"),
                                       dict(job("inspect", "Inspect the new edition", "@build"),
                                            recheck="T2", verify_outputs_of=["build"])])
                    return action("finish", "Current edition inspected")
                tid = ctx["task_id"]
                if ctx["worker"] == "build":
                    case.assertNotIn("acceptance", ctx)
                    case.assertEqual(ctx["output_verifiers"], {"Inspect count": "T2" if tid == "T1" else "T4"})
                    if tid == "T1" and not ctx["constraints"]:
                        case.data.write_text("18")
                        runner.submit("Change the count to 24")
                        case.assertTrue(adjusted.wait(5))
                        return result("First estimate")
                    if tid == "T1":
                        producer = case.store.read(case.run_id)["tasks"][0]
                        case.assertNotIn("output_snapshot", producer)
                        case.assertEqual(ctx["checkpoint"]["summary"], "First estimate")
                    case.data.write_text("24" if tid == "T1" else "36")
                    return result("Final count")
                return checked("Observed " + case.data.read_text(), check["criterion"])

        runner = Runner(self.store, lambda e: adjusted.set() if e["kind"] == "adjusted" else None, backend=Model())
        state = runner.drive(self.run_id)
        self.assertEqual(review_issues(state), {})
        first, inspected, newer, reinspected = self.store.read(self.run_id)["tasks"]
        self.assertEqual(first["revision"], 1)
        self.assertEqual(first["output_snapshot"]["files"], {"order.txt": hashlib.sha256(b"24").hexdigest()})
        self.assertEqual(inspected["verification"][0]["files"], first["output_snapshot"]["files"])
        self.assertEqual(newer["supersedes"], "T1")
        self.assertEqual(reinspected["supersedes"], "T2")
        self.assertIn("T3", reinspected["inputs"])
        self.assertEqual(newer["output_snapshot"]["files"], {"order.txt": hashlib.sha256(b"36").hexdigest()})
        self.assertEqual(reinspected["verification"][0]["files"], newer["output_snapshot"]["files"])

    def test_output_check_transfer_requires_explicit_unambiguous_scoped_verification(self):
        state = self.store.read(self.run_id)
        state.pop("team_size")
        check = criterion("Output count", ["order.txt", "settings"])
        writer = dict(job("build", "Write the order"), resources=dict(read=[], write=["order.txt"]), acceptance=[check])
        reader = dict(job("display", "Display the order", "@build"), resources=dict(read=["."], write=[]))
        def plan(*jobs):
            return validate_lead(action("delegate", "Publish the order", jobs), state)
        for jobs in ([writer], [writer, reader], [writer, dict(reader, acceptance=[check])]):
            self.assertNotIn("output_verifiers", plan(*jobs)["T1"])
        verifier = dict(reader, verify_outputs_of=["build"])
        rewrite = dict(job("rewrite", "Revise inputs"), resources=dict(read=[], write=["settings"]))
        for invalid, message in [
            ([writer, dict(verifier, inputs=[])], "dependency"),
            ([dict(writer, acceptance=[criterion("Informational")]), verifier], "declared writes"),
            ([writer, dict(verifier, resources=dict(read=["order.txt"], write=[]))], "read access"),
            ([writer, dict(verifier, resources=dict(read=["."], write=["settings"]))], "read-only"),
            ([writer, verifier, dict(verifier, worker="audit")], "one owner"),
            ([writer, verifier, rewrite], "Order"),
            ([writer, dict(rewrite, inputs=["@build"]), dict(verifier, inputs=["@rewrite"])], "Order"),
            ([writer, dict(verifier, acceptance=[criterion("Output count", ["settings"])])], "distinct labels"),
        ]:
            with self.subTest(message=message), self.assertRaisesRegex(WorkflowError, message):
                plan(*invalid)
        planned = plan(verifier, writer)
        self.assertEqual(planned["T2"]["output_verifiers"], {"Output count": "T1"})
        self.assertEqual(planned["T1"]["acceptance"], [check])
        for ordered in ([rewrite, dict(writer, inputs=["@rewrite"]), verifier],
                        [writer, verifier, dict(rewrite, inputs=["@display"])]):
            planned = plan(*ordered)
            self.assertEqual(sum(bool(t.get("output_verifiers")) for t in planned.values()), 1)

    def test_old_snapshots_and_safe_file_inputs(self):
        state = self.store.read(self.run_id)
        self.assertEqual(review_issues(state), {})
        for path in ("../outside", "/etc/passwd", "./file", "a//b"):
            with self.subTest(path=path), self.assertRaises(WorkflowError):
                validate_contract([criterion("Read", [path])], state)
        with self.assertRaisesRegex(WorkflowError, "answered"):
            validate_contract([criterion("Read", decisions=["Q8"])], state)
        (self.workspace / "symlink").symlink_to(self.root)
        os.mkfifo(self.workspace / "pipe")
        for path in ("pipe", "symlink", "symlink/anything", "../outside"):
            with self.subTest(path=path):
                self.assertIsNone(snapshot([criterion("Read", [path])], state)[0][path])
        self.assertEqual(snapshot([criterion("Read", ["missing"])], state)[0], {"missing":"missing"})

    def test_finish_reopens_large_receipt_inputs_after_the_lead_has_seen_them(self):
        files = ["trace.bin", "order.txt", "release.txt", "parts/receipt.txt"]
        (self.workspace / files[0]).write_bytes(bytes(2 * 1024 * 1024))
        release = self.workspace / "release.txt"
        release.write_text("10")
        parts = self.workspace / "parts"
        parts.mkdir()
        (parts / "receipt.txt").write_text("Packed")
        check = criterion("Release verified", files)
        run = self.store.create("Check regional shipment", self.workspace, "fixture")
        case = self

        class Model:
            def turn(self, role, thread, ctx, notify):
                if role == "worker":
                    return checked("Regional files inspected", check["criterion"])
                if not ctx["tasks"]:
                    return action("delegate", "Inspect regional inputs", [dict(job("qa", "Inspect"), acceptance=[check])])
                if ctx.get("plan_feedback"):
                    return action("finish_incomplete", "The inputs changed after inspection")
                case.assertEqual(ctx["evidence_review"], {})
                with case.data.open("r+b") as stream, mmap.mmap(stream.fileno(), 0) as mapped:
                    mapped[:] = b"21"
                old = release.stat()
                replacement = case.workspace / "replacement"
                replacement.write_text("11")
                os.utime(replacement, ns=(old.st_atime_ns, old.st_mtime_ns))
                replacement.replace(release)
                moved = parts.rename(case.root / "moved")
                parts.symlink_to(moved, target_is_directory=True)
                return action("finish", "Premature release")

        state = Runner(self.store, backend=Model()).drive(run)
        self.assertEqual(state["acceptance_status"], "incomplete")
        for name in files[1:]:
            self.assertIn(f"file {name} changed or cannot be checked", state["result"])

    def test_transitive_staleness_and_unrelated_tasks(self):
        state = self.store.read(self.run_id)
        state["tasks"] = [dict(id=tid, inputs=inputs, status="done") for tid, inputs in [
            ("T1", []), ("T2", ["T1"]), ("T3", ["T2"]), ("T4", ["T1"]), ("T5", [])]]
        state["tasks"][3]["supersedes"] = "T1"
        issues = review_issues(state)
        self.assertEqual(set(issues), {"T2", "T3"})
        self.assertIn("T4", issues["T3"][0])

    def test_delegated_receipt_is_visible_through_a_writer_and_future_consumers(self):
        check = criterion("Order matches", ["order.txt"])
        state = self.store.read(self.run_id)
        writer = dict(id="T1", inputs=[], status="done", acceptance=[check], output_verifiers={"Order matches": "T2"})
        writer["output_snapshot"] = dict(files={"order.txt": hashlib.sha256(b"12").hexdigest()}, decisions={})
        verifier = dict(id="T2", inputs=["T1"], status="ready", acceptance=[check])
        state["tasks"] = [writer, verifier]
        self.assertIn("waiting for T2", review_issues(state, ["T1"])["T1"][0])
        verifier.update(status="done", verification=[dict(criterion="Order matches", outcome="pass",
                        observation="Observed 12", files={"order.txt": hashlib.sha256(b"12").hexdigest()}, decisions={})])
        self.assertEqual(review_issues(state, ["T1"]), {})
        self.data.write_text("13")
        self.assertEqual(set(review_issues(state)), {"T2"})
        self.assertIn("T2", review_issues(state, ["T1"])["T1"][0])
        state["goals"].append("Reuse the order")
        state["tasks"].append(dict(id="T3", inputs=["T1"], status="done", assignment=2))
        self.assertIn("file order.txt changed", review_issues(state)["T3"][0])
        replacement = dict(verifier, id="T4", assignment=2, supersedes="T2", inputs=["T2", "T1"])
        replacement["verification"] = [dict(verifier["verification"][0], files={"order.txt": hashlib.sha256(b"13").hexdigest()})]
        state["tasks"].append(replacement)
        for reasons in review_issues(state, ["T1", "T3"]).values():
            self.assertIn("order.txt at delivery differs", reasons[0])
        self.assertEqual(set(review_issues(state, ["T1", "T3"])), {"T1", "T3"})
        self.data.write_text("12")
        replacement["verification"] = verifier["verification"]
        self.assertEqual(review_issues(state, ["T1", "T3"]), {})

    def test_random_peer_and_input_graphs_match_independent_reachability(self):
        state = self.store.read(self.run_id)
        for seed in range(256):
            with self.subTest(seed=seed):
                rng = random.Random(seed)
                ids = [f"T{i+1}" for i in range(rng.randrange(5, 26))]
                failed = rng.choice(ids)
                edges = {tid: set() for tid in ids}
                tasks, peers = [], []
                for index, tid in enumerate(ids):
                    inputs = rng.sample(ids[:index], rng.randrange(min(index, 3) + 1))
                    edges[tid].update(inputs)
                    tasks.append(dict(id=tid, status="done", inputs=inputs,
                                      acceptance=[criterion("Missing check")] if tid == failed else []))
                    for source in rng.sample(ids, rng.randrange(3)):
                        if source != tid:
                            peers.append(dict(id=f"P{len(peers)+1}", requester=tid, target_task=source,
                                              status="done", source_revision=0))
                            edges[tid].add(source)
                # Ask independently, for each consumer, whether any path leads to the failed check.
                def depends_on_failure(tid):
                    pending, visited = [tid], set()
                    while pending:
                        node = pending.pop()
                        if node == failed:
                            return True
                        if node not in visited:
                            visited.add(node)
                            pending.extend(edges[node] - visited)
                    return False
                affected = {tid for tid in ids if depends_on_failure(tid)}
                state.update(tasks=tasks, peer_requests=peers)
                self.assertEqual(set(review_issues(state)), affected)

    def test_reciprocal_peer_receipts_propagate_a_changed_source_without_scheduling_cycles(self):
        class Model:
            def turn(self, role, thread, ctx, notify):
                if role == "lead":
                    if not ctx["tasks"]:
                        return action("delegate", "Exchange evidence", [job("source", "Count"), job("verify", "Review")])
                    return action("finish", "Cross-checked both counts.")
                if "peer_request" in ctx:
                    return result("Counted 17 units")
                if ctx["peer_replies"]:
                    return result("Cross-checked count")
                other = "verify" if ctx["worker"] == "source" else "source"
                return dict(outcome="ask_peer", peer=other, summary="What did you count?", evidence=[])
        state = Runner(self.store, backend=Model()).drive(self.run_id)
        self.assertEqual([m["source_revision"] for m in state["peer_requests"]], [0, 0])
        self.assertEqual(review_issues(state), {})
        state["tasks"][0]["revision"] = 1
        self.assertIn("earlier revision of T1", " ".join(review_issues(state)["T2"]))
        state["tasks"].append(dict(id="T3", status="done", supersedes="T1", inputs=["T1"]))
        self.assertIn("replaced by T3", " ".join(review_issues(state)["T2"]))
        self.assertNotIn("T3", review_issues(state))
