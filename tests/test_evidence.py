"""Exercise acceptance against changed inputs, persisted handoffs and explicit rechecks."""
import hashlib
import os
import random
import subprocess
import tempfile
import unittest
from pathlib import Path

from orchestra_core.demo import action, job, result
from orchestra_core.engine import Runner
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

    def test_transitive_staleness_and_unrelated_tasks(self):
        state = self.store.read(self.run_id)
        state["tasks"] = [dict(id=tid, inputs=inputs, status="done") for tid, inputs in [
            ("T1", []), ("T2", ["T1"]), ("T3", ["T2"]), ("T4", ["T1"]), ("T5", [])]]
        state["tasks"][3]["supersedes"] = "T1"
        issues = review_issues(state)
        self.assertEqual(set(issues), {"T2", "T3"})
        self.assertIn("T4", issues["T3"][0])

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
