import io
import json
import os
import runpy
import subprocess
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
install = runpy.run_path(str(ROOT / "install"))["install"]


class InstallCommand(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.account = Path(tmp.name) / "sample account"
        self.account.mkdir()
        self.bin = self.account / ".local/bin"
        self.launcher = self.bin / "orchestra"

    def install(self, path=os.defpath, shell="/bin/bash"):
        with patch.object(Path, "home", return_value=self.account), redirect_stdout(io.StringIO()), \
                patch.dict(os.environ, {"PATH": path, "SHELL": shell, "ZDOTDIR": str(self.account)}):
            install()

    def test_install_from_a_checkout_preserves_existing_profiles_and_is_repeatable(self):
        login = self.account / ".bash_profile"
        login.write_text("# Existing login setup\n")
        self.install()
        profiles = [login, self.account / ".bashrc"]
        first = [p.read_bytes() for p in profiles]
        self.install()
        self.assertEqual([p.read_bytes() for p in profiles], first)
        self.assertTrue(first[0].startswith(b"# Existing login setup\n"))
        self.assertFalse((self.account / ".profile").exists())
        for profile in profiles:
            subprocess.run(["bash", "-n", str(profile)], check=True)
        self.assertEqual(self.launcher.resolve(), ROOT / "orchestra")
        self.assertEqual((self.bin / "codex-work").resolve(), self.launcher.resolve())
        env = dict(os.environ, PATH=str(self.bin) + os.pathsep + os.defpath,
                   ORCHESTRA_HOME=str(self.account / "state"))
        subprocess.run(["codex-work", "demo", "--batch"], cwd=self.account, env=env,
                       check=True, text=True, capture_output=True, timeout=15)
        reply = subprocess.run(["orchestra", "resume", "--interactive"], cwd=self.account, env=env,
                               input="2\n", check=True, text=True, capture_output=True, timeout=15)
        self.assertIn("Selected Orange Hall", reply.stdout)
        final = subprocess.check_output(["codex-work", "status", "--json"], cwd=self.account, env=env,
                                        text=True, timeout=15)
        self.assertEqual(json.loads(final)["phase"], "done")

    def test_existing_path_needs_no_shell_file(self):
        self.install(str(self.bin) + os.pathsep + os.defpath)
        self.assertTrue(self.launcher.is_file())
        self.assertFalse((self.account / ".bashrc").exists())
        self.assertFalse((self.account / ".profile").exists())

    def test_zsh_setup_uses_its_own_rc_file(self):
        self.install(shell="/bin/zsh")
        self.assertTrue((self.account / ".zshrc").is_file())
        self.assertFalse((self.account / ".bashrc").exists())

    def test_preserves_a_conflicting_command_and_a_dangling_link(self):
        other = self.account / "other"
        other.mkdir()
        command = other / "orchestra"
        command.write_text("#!/bin/sh\nexit 0\n")
        command.chmod(0o755)
        with self.assertRaisesRegex(SystemExit, "already exists"):
            self.install(str(other) + os.pathsep + os.defpath)
        self.assertFalse(self.bin.exists())
        self.bin.mkdir(parents=True)
        self.launcher.symlink_to("previous-checkout")
        with self.assertRaisesRegex(SystemExit, "already exists"):
            self.install()
        self.assertEqual(os.readlink(self.launcher), "previous-checkout")
        self.assertFalse((self.account / ".bashrc").exists())

    def test_upgrade_keeps_an_existing_checkout_link(self):
        self.bin.mkdir(parents=True)
        old = self.bin / "codex-work"
        old.symlink_to(ROOT / "codex-work")
        self.install(str(self.bin) + os.pathsep + os.defpath)
        self.assertEqual(old.readlink(), ROOT / "codex-work")
        self.assertEqual(old.resolve(), self.launcher.resolve())

    def test_install_keeps_an_independent_legacy_command(self):
        self.bin.mkdir(parents=True)
        old = self.bin / "codex-work"
        old.write_text("#!/bin/sh\nexit 42\n")
        old.chmod(0o755)
        self.install(str(self.bin) + os.pathsep + os.defpath)
        self.assertEqual(self.launcher.resolve(), ROOT / "orchestra")
        self.assertEqual(subprocess.run([str(old)]).returncode, 42)
