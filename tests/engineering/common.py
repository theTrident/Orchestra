"""Utilities shared by the two synthetic release exercises."""
import hashlib
import importlib.util
import json
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path


def prepare_output_directory(directory, *, temporary):
    """Ignore raw diagnostics in directories created by the harness."""
    if not temporary:
        try:
            directory.mkdir(parents=True)
        except FileExistsError:
            if directory.is_dir():
                return
            raise
    (directory / ".gitignore").write_text("*\n", encoding="utf-8")


def write(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, sort_keys=True, indent=2) + "\n", encoding="utf-8")


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def module(workspace, name):
    spec = importlib.util.spec_from_file_location(name, workspace / (name + ".py"))
    obj = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(obj)
    return obj


class Checks:
    def __init__(self):
        self.counts = {}
        self.examples = []

    def check(self, category, ok, detail=""):
        group = self.counts.setdefault(category, {"passed": 0, "failed": 0})
        group["passed" if ok else "failed"] += 1
        if not ok and group["failed"] <= 2:
            self.examples.append(f"{category}: {detail}")

    def result(self):
        return {"counts": self.counts, "failures": sum(g["failed"] for g in self.counts.values()),
                "checks": sum(sum(g.values()) for g in self.counts.values()), "examples": self.examples}


def command(workspace, argv, data=None, timeout=30):
    return subprocess.run([sys.executable, "-B", *argv], cwd=workspace,
                          input=None if data is None else json.dumps(data), text=True,
                          capture_output=True, timeout=timeout)


def regression_quality(workspace, starter, pairs, checks):
    suite = command(workspace, ["-m", "unittest", "discover", "-q"])
    checks.check("workspace_suite", suite.returncode == 0, suite.stderr[-450:])
    for name, test in pairs:
        args = ["-m", "unittest", "-q", test]
        green = command(workspace, args)
        detected = False
        if green.returncode == 0 and re.search(r"Ran [1-9]\d* tests?", green.stderr):
            with tempfile.TemporaryDirectory(prefix="orchestra-regression-") as dest:
                copy = Path(dest) / "fixture"
                shutil.copytree(workspace, copy, ignore=shutil.ignore_patterns(".git", "__pycache__"))
                shutil.copy2(starter / (name + ".py"), copy / (name + ".py"))
                old = command(copy, args)
                detected = old.returncode != 0 and "FAILED (" in old.stderr and "Failed to import test module" not in old.stderr
        checks.check("regression/" + name, detected, f"{test} must pass on the patch and fail when just {name} is reverted")
