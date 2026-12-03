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

    def test_shared_report_keeps_project_references_and_anonymizes_local_evidence(self):
        from unittest.mock import patch

        workspace = Path("/", "home", "example-user", "checkout with spaces")
        outside = workspace.parent / "another-project" / "private-notes.md"
        source = workspace / "src" / "sample.cc"
        address = ".".join(map(str, (10, 23, 45, 67)))
        host = "example-build-box"
        native = "example-child-id"
        run = "aa0000bb1111"
        thread = "example-lead-id"
        worker = "example-worker-id"
        state = dict(id=run, workspace=str(workspace), backend="codex", phase="workers",
                     lead=dict(thread=thread), workers={"review": dict(thread=worker)},
                     goals=[f"Inspect [sample]({source}:17) as {host}. See {run}."], questions=[],
                     events=[dict(kind="subagent", detail={"receiver_thread_ids": [native]})],
                     tasks=[dict(id="T1", worker="review", status="ready", instruction=f"Read '{outside}'",
                                 inputs=[], resources={"read": [str(source)], "write": [str(outside)]},
                                 checkpoint=result(f"Checked {source.as_uri()}", f"Threads {thread}, {worker}, {native}"))],
                     dispatch_waits={"T1": dict(reason=f"waiting for {outside}", since="2000-01-01T00:00:00Z")},
                     operator_messages=[dict(id="M1", text="Use `/status` and ./tools/check from this checkout")],
                     queued_tasks=[f"Contact git@{host} and https://{address}:8080/private-report",
                                   'Inspect USER="imported user" HOSTNAME=imported-builder'],
                     error=f"{address} failed. See https://github.com/example/project/issues/2. "
                           + "scp privatebox:/work/output/a.py . and ssh privatebox on privatebox." + "internal")
        original = copy.deepcopy(state)
        with patch("orchestra_core.share.socket.gethostname", return_value=host):
            report = handoff_report(state)
        self.assertEqual(original, state)
        for private in (str(workspace), "example-user", "another-project", str(outside), host,
                        address, "private-report", "privatebox", "imported user", "imported-builder", run, thread, worker, native):
            self.assertNotIn(private, report)
        for public in ("./src/sample.cc:17", "./src/sample.cc", "Workspace — .", "[local path]",
                       "[local endpoint]", "https://github.com/example/project/issues/2", "`/status`", "./tools/check"):
            self.assertIn(public, report)

    def test_paths_survive_workspace_moves_across_windows_wsl_and_macos(self):
        from pathlib import PurePosixPath, PureWindowsPath

        windows = PureWindowsPath("D:/", "Users", "Example User", "checkout")
        wsl = PurePosixPath("/mnt", "d", *windows.parts[1:])
        mac = PurePosixPath("/", "Users", "Example User", "checkout")
        for workspace, alias in ((windows, wsl), (wsl, windows), (mac, mac)):
            with self.subTest(workspace=workspace):
                external = alias.parent / "private" / "output"
                file = alias / "sub" / "example.py"
                state = dict(id="fixture-id", workspace=str(workspace), backend="codex", phase="done",
                             goals=["Inspect the sample"], questions=[], tasks=[],
                             result=f'{file}:9\n"{external}"\n{file.as_uri()}\n{external}\n{alias / ".." / "sibling"}')
                text = handoff_report(state)
                self.assertIn("./sub/example.py:9", text)
                for marker in ("Example User", "private", "sibling", "file://", str(workspace), str(alias)):
                    self.assertNotIn(marker, text)

    def test_root_workspace_does_not_publish_external_layout(self):
        from pathlib import PureWindowsPath

        path = Path("/", "home", "example-user", "note")
        drive_path = PureWindowsPath("Q:/", "Users", "example-user", "note")
        for workspace, file in (("/", path), ("Q:/", drive_path)):
            state = dict(id="fixture-id", workspace=workspace, backend="demo", phase="done",
                         goals=[str(file)], questions=[], tasks=[])
            self.assertNotIn("example-user", handoff_report(state))
