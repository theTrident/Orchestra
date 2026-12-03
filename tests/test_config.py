"""Keep independently installed Orchestra and legacy commands on compatible state."""
import os
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from orchestra_core.antigravity import agy_bin
from orchestra_core.backend import codex_bin
from orchestra_core.demo import GOAL
from orchestra_core.engine import Runner
from orchestra_core.store import Store


class Configuration(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.base = Path(directory.name)
        env = patch.dict(os.environ, {"XDG_STATE_HOME": str(self.base), "PATH": os.defpath}, clear=True)
        env.start()
        self.addCleanup(env.stop)

    def test_fresh_default_and_explicit_home_precedence(self):
        self.assertEqual(Store().root, self.base / "orchestra")
        self.assertFalse((self.base / "tt-workflow").exists())
        legacy, current = self.base / "legacy", self.base / "custom"
        with patch.dict(os.environ, TT_WORKFLOW_HOME=str(legacy)):
            self.assertEqual(Store().root, legacy)
            Store().create("Legacy run", self.base, "codex")
            with patch.dict(os.environ, ORCHESTRA_HOME=str(current)):
                self.assertEqual(Store().root, current)
                self.assertEqual(Store().runs(), [])
                self.assertEqual(Store(legacy).root, legacy)

    def test_legacy_runs_resume_in_place_and_both_default_roots_are_searchable(self):
        legacy = Store(self.base / "tt-workflow")
        old_run = legacy.create(GOAL, self.base, "demo")
        old_agy = legacy.create("Older Antigravity run", self.base, "agy")
        waiting = Runner(legacy).drive(old_run)
        self.assertEqual(Store().root, legacy.root)
        self.assertFalse((self.base / "orchestra").exists())
        current = Store(self.base / "orchestra")
        new_run = current.create("New Codex run", self.base, "codex")
        default = Store()
        self.assertEqual(default.root, current.root)
        self.assertEqual({run["id"] for run in default.runs()}, {old_run, old_agy, new_run})
        done = Runner(default).drive(old_run, answer=("Q1", "2"))
        self.assertEqual(done["workers"], waiting["workers"])
        self.assertEqual(legacy.read(old_run)["phase"], "done")
        self.assertFalse((current.root / old_run).exists())
        self.assertEqual(default.directory(old_agy), legacy.agy_runs / old_agy)

    def test_new_provider_options_override_legacy_settings(self):
        older, current = shutil.which("true"), shutil.which("false")
        with patch.dict(os.environ, TT_CODEX_BIN=older, TT_AGY_BIN=older):
            self.assertEqual((codex_bin(), agy_bin()), (older, older))
            with patch.dict(os.environ, ORCHESTRA_CODEX_BIN=current, ORCHESTRA_AGY_BIN=current):
                self.assertEqual((codex_bin(), agy_bin()), (current, current))
