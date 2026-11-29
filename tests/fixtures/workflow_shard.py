"""Run deterministic regression shards in a disposable benchmark checkout."""
import hashlib
import json
import subprocess
import sys
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path


def receipt(label, challenge, seeds):
    signature = hashlib.sha256((challenge + ":" + ",".join(map(str, seeds))).encode()).hexdigest()[:16]
    return f"{label}:{len(seeds)}:{signature}"


def run_shard(label):
    from test_virtual import VirtualWorkflows
    spec = json.loads(Path("shards.json").read_text())
    passed = []

    class Passes(unittest.TestResult):
        def addSuccess(self, test):
            super().addSuccess(test)
            passed.append(int(test.id().rsplit("_", 1)[1]))

    tests = unittest.TestSuite(VirtualWorkflows(f"test_order_{seed:03}") for seed in spec[label])
    outcome = tests.run(Passes())
    if not outcome.wasSuccessful() or len(passed) != len(spec[label]):
        raise RuntimeError(str(outcome.errors + outcome.failures))
    return receipt(label, spec["challenge"], passed)


def child(label):
    return subprocess.check_output([sys.executable, "-B", __file__, label], text=True).strip()


if __name__ == "__main__":
    mode, = sys.argv[1:]
    if mode == "parallel":
        with ThreadPoolExecutor(max_workers=2) as pool:
            print(*pool.map(child, ("left", "right")), sep="\n")
    else:
        for part in (("left", "right") if mode == "serial" else (mode,)):
            print(run_shard(part), flush=True)

