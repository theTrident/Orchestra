"""Exercise decision scope through the CLI and the contexts seen by saved teams."""
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from orchestra_core.demo import action, job, result
from orchestra_core.engine import Runner
from orchestra_core.store import Store, WorkflowError


CLI = Path(__file__).resolve().parents[1] / "orchestra"


class DecisionAgent:
    def turn(self, role, thread, context, notify):
        self.preferences = context["preferences"]
        return action("finish", "Recorded choice") if context["decisions"] else action("ask", "Choose a venue")


class PolicyScope(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.work = Path(folder.name)
        self.store = Store(self.work / "records")
        self.agent = DecisionAgent()

    def begin(self, backend, workspace=None):
        run = self.store.create("Choose a venue", workspace or self.work, backend)
        Runner(self.store, backend=self.agent).drive(run)
        return run

    def test_default_backend_and_project_preferences_in_real_turn_contexts(self):
        decisions = [
            ("codex", "One-off answer", {}),
            ("agy", "Use local pricing", {"remember": "Use local pricing"}),
            ("agy", "Capacity matters", {"remember_project": "Favor larger venues"}),
        ]
        for backend, answer, opts in decisions:
            run = self.begin(backend)
            Runner(self.store, backend=self.agent).drive(run, answer=("Q1", answer), **opts)
        self.begin("codex")
        self.assertEqual(self.agent.preferences, ["Favor larger venues"])
        self.begin("agy")
        self.assertCountEqual(self.agent.preferences, ["Use local pricing", "Favor larger venues"])
        elsewhere = self.work / "other"
        elsewhere.mkdir()
        self.begin("agy", elsewhere)
        self.assertEqual(self.agent.preferences, [])

    def test_invalid_or_stale_choice_cannot_publish_a_rule(self):
        run = self.begin("codex")
        original = self.store.read(run)
        for qid, options in (("Q2", {"remember_project": "Project rule"}),
                             ("Q1", {"remember_project": "  "}),
                             ("Q1", {"remember": "Backend", "remember_project": "Project"})):
            with self.subTest(qid=qid, options=options), self.assertRaises(WorkflowError):
                Runner(self.store, backend=self.agent).drive(run, answer=(qid, "Teal"), **options)
            self.assertEqual(self.store.read(run), original)

    def test_preference_lookup_outside_the_driver_refreshes_a_stale_snapshot(self):
        run = self.begin("codex")
        waiting = self.store.read(run)
        self.assertEqual(self.store.preferences(waiting), [])
        external = Store(self.store.root)
        Runner(external, backend=self.agent).drive(run, answer=("Q1", "Capacity"), remember="Favor capacity")
        self.assertEqual(self.agent.preferences, ["Favor capacity"])
        self.assertEqual(self.store.preferences(waiting), ["Favor capacity"])

    def test_named_workers_receive_their_provider_and_project_preferences(self):
        for backend, options in (("codex", {"remember": "Use local tools"}),
                                 ("agy", {"remember": "Check the catalog"}),
                                 ("agy", {"remember_project": "Keep receipts"})):
            run = self.begin(backend)
            Runner(self.store, backend=self.agent).drive(run, answer=("Q1", "Accepted"), **options)
        roster = {"writer": "codex", "reviewer": "agy"}
        run = self.store.create("Review the catalog", self.work, "codex", worker_backends=roster)
        observed = {}

        class Readers:
            def turn(self, role, thread, ctx, notify):
                observed[ctx.get("worker", "lead")] = set(ctx["preferences"])
                if role == "worker":
                    return result("Catalog checked")
                if ctx["tasks"]:
                    return action("finish", "Review complete")
                return action("delegate", "Check the catalog", [job("writer", "Draft"), job("reviewer", "Review", "@writer")])

        Runner(self.store, backend=Readers()).drive(run)
        self.assertEqual(observed, {"lead": {"Use local tools", "Keep receipts"},
                                    "writer": {"Use local tools", "Keep receipts"},
                                    "reviewer": {"Check the catalog", "Keep receipts"}})

    def test_external_preference_change_reaches_next_worker_without_reading_unchanged_history(self):
        decision = self.begin("agy")
        unchanged = self.store.create("Older job", self.work, "codex")
        active = self.store.create("Inspect source data", self.work, "codex", team_size=2)
        external = Store(self.store.root)
        observed = []

        class Readers:
            def turn(self, role, thread, ctx, notify):
                observed.append((ctx.get("worker", "lead"), ctx["preferences"]))
                if role == "worker":
                    if ctx["worker"] == "first":
                        Runner(external, backend=DecisionAgent()).drive(
                            decision, answer=("Q1", "Keep raw data"), remember_project="Keep raw data")
                    return result("Inspection complete")
                if not ctx["tasks"]:
                    return action("delegate", "Read in sequence", [job("first", "Read"), job("second", "Verify", "@first")])
                return action("finish", "Readings verified")

        with patch.object(self.store, "read", wraps=self.store.read) as reads:
            state = Runner(self.store, backend=Readers()).drive(active)
            snapshots = [call.args for call in reads.call_args_list]
            self.assertEqual(snapshots.count((active,)), 1)
            self.assertEqual(snapshots.count((unchanged,)), 1)
        self.assertEqual(observed, [("lead", []), ("first", []), ("second", ["Keep raw data"]),
                                    ("lead", ["Keep raw data"])])
        collision = self.store.root / decision
        collision.mkdir()
        self.assertEqual(self.store.preferences(state), [])
        collision.rmdir()
        self.assertEqual(self.store.preferences(state), ["Keep raw data"])
        external.directory(decision).rename(self.work / "archived")
        self.assertEqual(self.store.preferences(state), [])

    def test_script_and_interactive_entry_points(self):
        env = dict(os.environ, ORCHESTRA_HOME=str(self.store.root))

        def cli(*args, stdin=None):
            return subprocess.run([str(CLI), *args], cwd=self.work, env=env, input=stdin,
                                  capture_output=True, text=True, timeout=15, check=True).stdout

        cli("demo", "--batch")
        run = self.store.runs()[0]["id"]
        cli("answer", run, "Q1", "1", "--remember-project", "Keep decisions concise", "--batch")
        q = self.store.read(run)["questions"][-1]
        self.assertEqual((q["answer"], q["remember"], q["remember_scope"]),
                         ("Budget first", "Keep decisions concise", "project"))

        output = cli("demo", "--interactive", stdin="/remember-project\n/remember-project Capacity first\n/quit\n")
        self.assertIn("Use /remember-project RULE", output)
        self.begin("agy")
        self.assertCountEqual(self.agent.preferences, ["Keep decisions concise", "Capacity first"])
