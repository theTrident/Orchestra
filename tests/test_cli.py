import json
import os
import re
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
COMMAND = str(ROOT / "orchestra")


class Terminal(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.env = dict(os.environ, ORCHESTRA_HOME=str(Path(self.tmp.name)/"records"), PYTHONDONTWRITEBYTECODE="1")

    def invoke(self, *args, stdin=None, cwd=None, command=COMMAND):
        return subprocess.run([command, *args], cwd=cwd or self.tmp.name, env=self.env, input=stdin,
                              text=True, capture_output=True, timeout=20)

    def call(self, *args, stdin=None, ok=True, cwd=None):
        reply = self.invoke(*args, stdin=stdin, cwd=cwd)
        self.assertEqual(reply.returncode == 0, ok, reply.stderr)
        return reply.stdout

    def test_version_identifies_the_installed_checkout_from_another_directory(self):
        subprocess.run(["git", "init", "-q", self.tmp.name], check=True)
        self.env["GIT_DIR"] = str(Path(self.tmp.name) / ".git")
        self.env["GIT_OBJECT_DIRECTORY"] = str(Path(self.tmp.name) / "foreign-objects")
        current = self.call("--version").strip()
        self.assertTrue(current.startswith("Orchestra "))
        self.assertEqual(self.invoke("--version", command=str(ROOT / "codex-work")).stdout.strip(), current)
        if (ROOT / ".git").exists():
            head = subprocess.check_output(["git", "-C", str(ROOT), "rev-parse", "HEAD"], text=True).strip()
            self.assertIn(head[:7], current)
        self.assertFalse(Path(self.env["ORCHESTRA_HOME"]).exists())

    def test_public_batch_entry_and_stale_reply(self):
        text = self.call("demo", "--batch")
        run = re.search(r"Run ID  ([0-9a-f]+)", text).group(1)
        self.assertIn(run, self.call("list"))
        waiting = json.loads(self.call("status", run, "--json"))
        self.assertEqual(waiting["phase"], "waiting")
        first = waiting["tasks"][0]
        self.assertIn(f"[work] {first['id']} -> {first['worker']}: {first['instruction']}", text)
        self.assertIn("[thread] Started a session for lead", text)
        self.call("answer", run, "Q1", "Capacity first", "--batch")
        self.call("answer", run, "Q1", "budget", "--batch", ok=False)
        final = json.loads(self.call("status", run, "--json"))
        self.assertIn("140", final["result"])
        self.assertEqual(final["workers"], waiting["workers"])

    def test_interactive_demo_from_main_prompt(self):
        text = self.call(stdin="/demo\n1\n")
        self.assertIn("Your decision", text)
        self.assertIn("Selected Teal Hall", text)

    def test_foreground_shows_workers_and_prompts_across_assignments(self):
        text = self.call(stdin="/demo\n\n1\ninvalid\n125\n/quit\n")
        waiting, after_answer = text.split("Your decision", 1)
        self.assertIn("Progress appears here automatically. Reply when prompted.", waiting)
        self.assertIn("Teal is working on T1.", waiting)
        self.assertIn("Orange is working on T2.", waiting)
        self.assertIn("analysis is working on T3 using results from T1, T2.", waiting)
        self.assertIn("analysis sent T3 to the lead.", waiting)
        self.assertIn("1. Budget first", waiting)
        self.assertIn("number or text", after_answer)
        self.assertIn("analysis is working on T4 using results from T3.", after_answer)
        self.assertIn("analysis is working on T7 using results from T5, T6.", after_answer)

        state = json.loads(self.call("status", "--json"))
        self.assertEqual(text.count(state["questions"][0]["text"]), 1)
        for event in state["events"]:
            if event["kind"] == "finish":
                self.assertEqual(text.count(event["text"]), 1)
        detail = state["tasks"][0]["instruction"]
        self.assertTrue(any(e["kind"] == "work" and detail in e["text"] for e in state["events"]))
        self.assertNotIn(detail, text)
        self.assertNotIn(state["lead"]["thread"], text)
        self.assertNotIn("[work]", text)

    def test_quit_then_resume_interactively(self):
        text = self.call("demo", "--interactive", stdin="/quit\n")
        run = re.search(r"Run ID  ([0-9a-f]+)", text).group(1)
        text = self.call("resume", run, "--interactive", stdin="2\n")
        self.assertIn("Selected Orange Hall", text)

    def test_legacy_launcher_and_shortcuts_share_the_same_run(self):
        old = self.invoke("demo", "--batch", command=str(ROOT / "codex-work"))
        self.assertEqual(old.returncode, 0, old.stderr)
        before = json.loads(self.call("status", "--json"))
        self.assertIn(before["id"], old.stdout)
        self.call(stdin="/resume\n2\n")
        after = json.loads(self.call("status", "--json"))
        self.assertEqual((after["phase"], after["id"], after["workers"]), ("done", before["id"], before["workers"]))
        self.assertEqual(after["questions"][0]["answer"], "Capacity first")

    def test_shortcuts_are_scoped_to_the_workspace(self):
        other = Path(self.tmp.name) / "another project"
        other.mkdir()
        self.call("demo", "--batch")
        original = json.loads(self.call("status", "--json"))
        self.assertIn("No runs in this workspace", self.call("status", cwd=other))
        self.call("resume", "--batch", cwd=other, ok=False)
        self.assertEqual(json.loads(self.call("status", original["id"], "--json", cwd=other)), original)
        self.call("demo", "--batch", cwd=other)
        alias = other.with_name("linked-project")
        alias.symlink_to(other)
        self.call("resume", "--interactive", stdin="1\n", cwd=alias)
        self.assertEqual(json.loads(self.call("status", "--json", cwd=other))["phase"], "done")
        self.assertEqual(json.loads(self.call("status", "--json")), original)

    def test_run_listings_keep_only_the_latest_goal_and_leave_saved_history_intact(self):
        from orchestra_core.store import Store

        store = Store(self.env["ORCHESTRA_HOME"])
        run = store.create("Earlier assignment", self.tmp.name, "demo")
        state = store.read(run)
        state["goals"].append("Review receipts")
        state.update(phase="done", acceptance_status="incomplete", result="Missing receipts")
        state["events"].append(dict(kind="finish", text=state["result"]))
        store.save(state)

        row, = store.runs(summaries=True)
        self.assertEqual(row["goals"], ["Review receipts"])
        for field in ("events", "tasks", "questions", "workers", "result"):
            self.assertNotIn(field, row)
        self.assertEqual(self.call("list"), f"{run}  Closed with outstanding checks  demo  Review receipts\n")
        self.assertEqual(store.runs(), [state])
        self.assertEqual(json.loads(self.call("status", "--json")), state)

    def test_multiple_runs_can_be_chosen_by_number_without_guessing(self):
        def demo():
            return re.search(r"Run ID  ([0-9a-f]+)", self.call("demo", "--batch"))[1]
        first, second = demo(), demo()
        rows = self.call("status")
        self.assertIn(first, rows)
        number = re.search(rf"^\s*(\d+)\. {second} ", rows, re.M)[1]
        for args in (("resume", "--batch"), ("status", "--json")):
            with self.subTest(command=args):
                result = self.invoke(*args)
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(result.stdout, "")
                self.assertIn(first, result.stderr)
                self.assertIn(second, result.stderr)
        self.call("resume", "--interactive", stdin="/quit\n")
        output = self.call("resume", "--interactive", stdin=f"0\ninvalid\n{number}\n2\n")
        self.assertIn("Enter a number", output)
        self.assertIn("Selected Orange Hall", output)
        self.assertEqual(json.loads(self.call("status", second, "--json"))["phase"], "done")
        still_open = json.loads(self.call("status", "--json"))
        self.assertEqual((still_open["id"], still_open["phase"]), (first, "waiting"))

    def test_idle_workspace_prioritizes_last_update_and_surfaces_legacy_ties(self):
        paths = []
        for stamp in ("2026-01-02T01:00:00+00:00", "2026-01-01T01:00:00+00:00"):
            self.call("demo", "--interactive", stdin="1\n")
            match = next(p for p in Path(self.env["ORCHESTRA_HOME"]).glob("*/state.json") if p not in paths)
            state = json.loads(match.read_text())
            state["updated"] = stamp
            match.write_text(json.dumps(state))
            paths.append(match)
        latest = json.loads(self.call("status", "--json"))
        self.assertEqual(latest["id"], paths[0].parent.name)
        state["updated"] = latest["updated"]
        paths[1].write_text(json.dumps(state))
        choice = self.call("resume", "--interactive", stdin="/quit\n")
        for path in paths:
            self.assertIn(path.parent.name, choice)

    def test_resume_a_finished_team_for_new_work_even_with_another_run_open(self):
        self.call("demo", "--interactive", stdin="1\n/quit\n")
        before = json.loads(self.call("status", "--json"))
        self.call("demo", "--batch")
        active = json.loads(self.call("status", "--json"))
        self.assertNotEqual(before["id"], active["id"])
        menu = self.call("resume", "--interactive", stdin="/quit\n")
        number = re.search(rf"^\s*(\d+)\. {before['id']} ", menu, re.M)[1]
        result = self.call("resume", "--interactive", stdin=f"{number}\nbad\n125\n/quit\n")
        self.assertIn("is short by 25 seats", result)
        self.assertIn("has 15 spare seats", result)
        after = json.loads(self.call("status", before["id"], "--json"))
        self.assertEqual(after["lead"], before["lead"])
        self.assertEqual(after["workers"], before["workers"])
        self.assertEqual(after["tasks"][:4], before["tasks"])
        self.assertEqual(after["goals"], [*before["goals"], "Check both venues for 125 guests."])
        self.assertEqual([t["assignment"] for t in after["tasks"]], [1]*4 + [2]*3)
        self.assertEqual([t["inputs"] for t in after["tasks"][4:]], [["T1"], ["T2"], ["T5", "T6"]])
        self.assertIn("analysis <- T5, T6", self.call("status", before["id"]))
        self.assertEqual([e["text"] for e in after["events"] if e["kind"] == "finish"], [before["result"], after["result"]])
        self.assertEqual(json.loads(self.call("status", active["id"], "--json")), active)

    def test_engineering_shortcuts_forward_the_terminal_mode(self):
        from orchestra_core.cli import main
        for case, flag in (("dma", "--interactive"), ("telemetry", "--batch")):
            with self.subTest(case=case), patch("orchestra_core.cli.os.execv", side_effect=SystemExit(17)) as launch:
                with self.assertRaises(SystemExit) as exit_status:
                    main(["demo", case, flag])
                self.assertEqual(exit_status.exception.code, 17)
                executable, argv = launch.call_args.args
                self.assertEqual(argv[:4], [executable, "-B", str(ROOT / "tests/engineering_cases.py"), case])
                self.assertEqual(argv[4:], ["--interactive"] if flag == "--interactive" else [])

    def test_bad_codex_path_fails_visibly(self):
        self.env["ORCHESTRA_CODEX_BIN"] = "/does/not/exist"
        self.call("start", "Synthetic test", "--batch", ok=False)
        self.assertIn("Synthetic test", self.call("list"))

    def test_backend_selection_and_preflight(self):
        self.env.update(ORCHESTRA_AGY_BIN="/no-such-agy", ORCHESTRA_CODEX_BIN="/no-such-codex")
        for invocation, stdin in [
            (("--backend", "agy", "start", "Synthetic task"), None),
            (("start", "--backend", "antigravity", "Synthetic task"), None),
            (("--backend", "gemini"), "Synthetic task\n"),
            ((), "/backend invalid discarded text\n/backend agy Synthetic task\n"),
        ]:
            with self.subTest(invocation=invocation):
                result = self.invoke(*invocation, stdin=stdin)
                self.assertEqual(result.returncode, 1)
                self.assertIn("/no-such-agy", result.stderr)
                run = re.search(r"Run ID  ([0-9a-f]+)", result.stdout)[1]
                state = json.loads(self.call("status", run, "--json"))
                self.assertEqual((state["backend"], state["goals"]), ("agy", ["Synthetic task"]))
        before = self.call("list")
        for options in (("--solo",), ("--sandbox", "read-only"), ("--sandbox", "workspace-write")):
            self.call("start", "Synthetic task", "--backend", "agy", *options, ok=False)
        self.assertEqual(self.call("list"), before)

    def test_backend_override_is_resolved_before_workspace_change(self):
        work = Path(self.tmp.name) / "project"
        work.mkdir()
        self.env["ORCHESTRA_AGY_BIN"] = "./provider"
        for folder in (Path(self.tmp.name), work):
            launcher = folder / "provider"
            launcher.write_text(f"#!/bin/sh\necho chosen-{folder.name} >&2\nexit 1\n")
            launcher.chmod(0o700)
        result = self.invoke("start", "Check executable selection", "--workspace", str(work), "--backend", "agy")
        self.assertEqual(result.returncode, 1)
        self.assertIn("chosen-" + Path(self.tmp.name).name, result.stderr)
        self.assertNotIn("chosen-project", result.stderr)

    def test_explicit_resume_provider_cannot_switch_a_saved_team(self):
        self.env.update(ORCHESTRA_AGY_BIN="/no-such-agy", ORCHESTRA_CODEX_BIN="/no-such-codex")
        demo = self.call("demo", "--batch")
        run = re.search(r"Run ID  ([0-9a-f]+)", demo)[1]
        direct = self.invoke("--backend", "agy", "resume", run, "--batch")
        self.assertIn("differs from this saved team", direct.stderr)
        prompted = self.invoke(stdin="/backend agy /resume\n")
        self.assertIn("No agy runs", prompted.stderr)
        before = self.call("list")
        conflict = self.invoke("--backend", "codex", "start", "--backend", "agy", "Synthetic")
        self.assertIn("Choose a single backend", conflict.stderr)
        self.assertEqual(before, self.call("list"))

    def test_report_and_slash_report_preserve_saved_team(self):
        self.call("demo", "--batch")
        before = self.call("status", "--json")
        report = self.call("report")
        self.assertIn("Open decision Q1", report)
        run = json.loads(before)["id"]
        self.assertIn(report.rstrip(), self.call("resume", run, "--interactive", stdin="/report\n/quit\n"))
        self.assertEqual(self.call("status", "--json"), before)

    def test_damaged_run_is_reported_and_other_workflows_can_progress(self):
        damaged = Path(self.env["ORCHESTRA_HOME"]) / "cafebeef1234"
        damaged.mkdir(parents=True)
        statefile = damaged / "state.json"
        for data in (b'{"partial":', b'[]', b'{}', b'\xff'):
            with self.subTest(data=data):
                statefile.write_bytes(data)
                waiting = self.call("demo", "--batch")
                run_id = re.search(r"Run ID  ([0-9a-f]+)", waiting).group(1)
                self.assertIn("Completed", self.call("answer", run_id, "Q1", "1", "--batch"))
                listing = subprocess.run([COMMAND, "list"], env=self.env, cwd=self.tmp.name,
                                         capture_output=True, text=True, timeout=10)
                self.assertIn(run_id, listing.stdout)
                self.assertIn(damaged.name, listing.stderr)
                self.call("status", damaged.name, ok=False)
                self.assertEqual(statefile.read_bytes(), data)
