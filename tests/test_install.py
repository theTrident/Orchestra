import io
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
        self.launcher = self.bin / "codex-work"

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
        self.assertEqual(self.launcher.resolve(), ROOT / "codex-work")
        env = dict(os.environ, PATH=str(self.bin) + os.pathsep + os.defpath,
                   TT_WORKFLOW_HOME=str(self.account / "state"))
        reply = subprocess.run(["codex-work", "demo", "--interactive"], cwd=self.account, env=env,
                               input="2\n", text=True, capture_output=True, timeout=15)
        self.assertEqual(reply.returncode, 0, reply.stderr)
        self.assertIn("Selected Orange Hall", reply.stdout)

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
        command = other / "codex-work"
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
