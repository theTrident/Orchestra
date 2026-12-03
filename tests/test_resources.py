"""Concurrency guarantees for declared paths and logical resources within a team."""
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from test_coordination import Model
from test_evidence import checked, criterion
from orchestra_core.coordination import commit_jobs
from orchestra_core.demo import action, job, result
from orchestra_core.engine import Runner
from orchestra_core.protocol import validate_lead
from orchestra_core.resources import combine_resources, conflicts, resource_conflict
from orchestra_core.store import Store, WorkflowError


def assignment(name, *, read=(), write=()):
    return dict(job(name, f"Record {name}"), resources={"read": list(read), "write": list(write)})


class SharedResources(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.work = Path(self.temp.name)
        self.store = Store(self.work / "state")
        self.run = self.store.create("Check synthetic build artifacts", self.work, "fixture")

    def test_reader_overlap_disjoint_writer_and_conflicting_writer(self):
        (self.work / "build").mkdir()
        (self.work / "build-link").symlink_to("build", target_is_directory=True)
        jobs = [
            assignment("inspect", read=["build"]),
            assignment("report", read=["build-link/output"]),
            assignment("update", write=["build/output"]),
            assignment("other", write=["builds"]),
        ]
        together = threading.Barrier(3, timeout=5)

        def work(ctx):
            if ctx["worker"] != "update":
                together.wait()
            return result("Verified")

        state = Runner(self.store, backend=Model(jobs, work)).drive(self.run)
        events = [(e["kind"], e.get("actor")) for e in state["events"]]
        for reader in ("inspect", "report"):
            self.assertLess(events.index(("delivered", reader)), events.index(("work", "update")))
        self.assertEqual(state["tasks"][1]["resources"]["read"], [str(self.work / "build/output")])

    def test_peer_request_releases_conflicting_device_until_resumed(self):
        jobs = [assignment(name, write=["@test-device"]) for name in ("count", "audit")]

        def work(ctx):
            self.assertEqual(ctx["resources"]["write"], ["@test-device"])
            if "peer_request" in ctx:
                return result("Serial device reading", "17")
            if ctx["worker"] == "count" and not ctx["peer_replies"]:
                return dict(outcome="ask_peer", peer="audit", summary="Read the device", evidence=[])
            return result("Verified")

        state = Runner(self.store, backend=Model(jobs, work)).drive(self.run)
        self.assertEqual(state["peer_requests"][0]["result"]["evidence"], ["17"])
        self.assertTrue(all(task["status"] == "done" for task in state["tasks"]))

    def test_acceptance_files_are_shared_reads_through_revision_and_recheck(self):
        manifest = self.work / "manifest.txt"
        manifest.write_text("ready")
        check = criterion("Manifest is ready", [manifest.name])
        jobs = [dict(job("verify", "Check the manifest"), acceptance=[check]),
                dict(assignment("write", write=[manifest.name]), acceptance=[check]),
                assignment("other", write=["logs"])]
        together = threading.Barrier(2, timeout=5)

        def work(ctx):
            if ctx["worker"] == "other":
                together.wait()
                return result("Logs recorded")
            if ctx["worker"] == "verify":
                self.assertEqual(ctx["resources"], {"read": [str(manifest)], "write": []})
                together.wait()
            else:
                self.assertEqual(ctx["resources"], {"read": [], "write": [str(manifest)]})
                manifest.write_text("ready")
            return checked(manifest.read_text(), check["criterion"])

        state = Runner(self.store, backend=Model(jobs, work)).drive(self.run)
        events = [(e["kind"], e.get("actor")) for e in state["events"]]
        self.assertLess(events.index(("delivered", "verify")), events.index(("work", "write")))
        recheck = dict(job("verify", "Recheck the manifest"), recheck="T1")
        planned = validate_lead(action("delegate", "Recheck", [recheck]), state)
        new_task, = planned.values()
        self.assertEqual(new_task["resources"]["read"], [str(manifest)])
        commit_jobs(state, planned)
        extra = criterion("Inspect configuration", ["settings.txt"])
        revision = dict(job("verify", "Also inspect the configuration"), acceptance=[extra])
        adjusted = validate_lead(action("adjust", "Include configuration", [revision]), state, live=True)
        self.assertEqual(adjusted[new_task["id"]]["resources"]["read"], [str(manifest), str(self.work / "settings.txt")])

    def test_running_revision_waits_for_newly_required_resource(self):
        jobs = [assignment("edit", write=["@source"]), assignment("build", write=["@builder"]),
                assignment("inspect", read=["@source"])]
        editing, building, inspecting, adjusted = (threading.Event() for _ in range(4))
        release_edit, release_build = threading.Event(), threading.Event()
        revised = assignment("edit", write=["@builder"])

        def work(ctx):
            if ctx["worker"] == "build":
                building.set()
                self.assertTrue(release_build.wait(8))
            elif ctx["worker"] == "inspect":
                inspecting.set()
            elif not ctx["checkpoint"]:
                editing.set()
                self.assertTrue(release_edit.wait(8))
                self.assertEqual(ctx["resources"]["write"], ["@source"])
            else:
                self.assertEqual(ctx["resources"]["write"], ["@builder", "@source"])
            return result("Verified")

        def report(event):
            if event["kind"] == "adjusted":
                adjusted.set()

        def review(_ctx):
            return action("adjust", "Also reserve the builder", [revised])

        runner = Runner(self.store, report, Model(jobs, work, review))
        with ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(runner.drive, self.run)
            try:
                self.assertTrue(editing.wait(6) and building.wait(6))
                runner.submit("Have edit use the builder as well")
                self.assertTrue(adjusted.wait(6))
                release_edit.set()
                self.assertTrue(inspecting.wait(6))
            finally:
                release_edit.set()
                release_build.set()
            state = future.result(timeout=10)
        events = [(e["kind"], e.get("actor")) for e in state["events"]]
        edit_starts = [i for i, event in enumerate(events) if event == ("work", "edit")]
        self.assertEqual(len(edit_starts), 2)
        self.assertLess(events.index(("delivered", "build")), edit_starts[1])

    def test_read_only_rechecks_overlap_and_block_a_conflicting_writer(self):
        sources = {"planner": "planner.py", "replay": "replay.py"}
        writers = [assignment(worker, write=[path]) for worker, path in sources.items()]
        readers = [
            dict(assignment("planner", read=["work-order.txt"]), recheck="T1"),
            dict(assignment("replay", read=["planner.py"]), recheck="T2"),
            assignment("publish", write=["planner.py"]),
        ]
        meet = threading.Barrier(2, timeout=5)
        planner_file = self.work / "planner.py"

        def work(ctx):
            worker = ctx["worker"]
            if worker == "publish":
                planner_file.write_text("revised")
            elif "recheck" in ctx:
                self.assertFalse(ctx["resources"]["write"])
                self.assertIn(str(self.work / sources[worker]), ctx["resources"]["read"])
                meet.wait()
                self.assertEqual(planner_file.read_text(), "initial")
            else:
                (self.work / sources[worker]).write_text("initial")
            return result("Verified")

        class TwoStages(Model):
            def turn(model, role, thread, ctx, notify):
                if role == "lead" and len(ctx["tasks"]) == len(writers):
                    return action("delegate", "Verify the saved files and publish", readers)
                return super().turn(role, thread, ctx, notify)

        state = Runner(self.store, backend=TwoStages(writers, work)).drive(self.run)
        self.assertEqual(planner_file.read_text(), "revised")
        events = [(event["kind"], event.get("task")) for event in state["events"]]
        for tid in ("T3", "T4"):
            self.assertLess(events.index(("delivered", tid)), events.index(("work", "T5")))
        for task in state["tasks"][:2]:
            self.assertEqual(task["resources"]["write"], [str(self.work / sources[task["worker"]])])

    def test_only_explicit_read_only_rechecks_may_release_writes(self):
        state = self.store.read(self.run)
        first = assignment("verify", read=["spec"], write=["out", "@board"])
        commit_jobs(state, validate_lead(action("delegate", "Prepare", [first]), state))
        reads = {"read": ["out"], "write": []}

        def plan(job, live=False):
            return next(iter(validate_lead(action("adjust" if live else "delegate", "Review", [job]),
                                           state, live=live).values()))["resources"]

        update = dict(job("verify", "Inspect out"), resources=reads)
        original = state["tasks"][0]["resources"]
        self.assertEqual(plan(update, live=True), original)
        state["tasks"][0].update(status="done", result=result("Ready"))
        base = dict(job("verify", "Check the output"), recheck="T1")
        for requested in ({}, {"resources": {"read": [], "write": []}},
                          {"resources": {"read": ["out"], "write": ["@board"]}}):
            self.assertEqual(plan(dict(base, **requested)), original)
        self.assertEqual(plan(dict(base, resources=reads)),
                         {"read": sorted([str(self.work / "spec"), str(self.work / "out"), "@board"]), "write": []})

    def test_normalized_claims_and_legacy_adjustment(self):
        state = self.store.read(self.run)
        jobs = [assignment("build", read=["tmp/../cache", "@gpu:0"], write=["cache"])]
        commit_jobs(state, validate_lead(action("delegate", "Build", jobs), state))
        claims = state["tasks"][0]["resources"]
        self.assertEqual(claims, {"read": ["@gpu:0"], "write": [str(self.work / "cache")]})
        self.assertEqual(validate_lead(action("adjust", "Unchanged", [job("build", "Record build")]), state, live=True), {})
        for name in ("", "@", "@bad id", "cache/*.o", "cache\x00"):
            with self.subTest(name=name), self.assertRaises(WorkflowError):
                validate_lead(action("delegate", "Bad declaration", [assignment("bad", write=[name])]), state)
        other = combine_resources(self.work, {}, {"write": ["@gpu:01"]})
        self.assertFalse(conflicts(claims, other))
        self.assertEqual(resource_conflict({"read": [str(self.work / "cache/unit")]}, claims),
                         ("read", str(self.work / "cache/unit"), "write", str(self.work / "cache")))
