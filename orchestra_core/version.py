"""Identify the installed checkout or a source archive made by Git."""
import os
from pathlib import Path
import subprocess


def checkout_version():
    root = Path(__file__).resolve().parents[1]
    if (root / ".git").exists():
        try:
            # A shell or Git hook can export the caller's index, object database and worktree.
            env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
            result = subprocess.run(
                ["git", "--no-optional-locks", "-C", str(root), "describe", "--tags", "--match",
                 "v[0-9]*", "--long", "--always", "--dirty"],
                env=env, capture_output=True, text=True, timeout=3)
            if result.returncode == 0 and result.stdout.strip():
                return "Orchestra " + result.stdout.strip()
        except (OSError, subprocess.TimeoutExpired):
            pass
    revision = "$Format:%h$"
    return "Orchestra " + (revision if not revision.startswith("$") else "(source version unavailable)")
