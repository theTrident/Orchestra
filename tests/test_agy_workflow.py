"""Exercise a complete Antigravity team through separate CLI processes.

Run this file with --live to repeat the scenario on a signed-in Antigravity CLI.
"""
import json
import os
from pathlib import Path
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
CLI = ROOT / "orchestra"
GOAL = (
    "Synthetic shipping exercise. Use only the numbers in this prompt. Have a worker named count "
    "total 3 trays of 11 items and 2 trays of 7 items. Count must call one native subagent to "
    "independently check the arithmetic and wait for its reply. A second worker named pack must "
    "receive count's delivery as an input and calculate how many whole cartons are needed at "
    "each of two capacities, 8 and 12 items. Round up. Ask me to choose a carton capacity before "
    "finishing. In your conclusion give BATCH-A=N with N replaced by the chosen carton count."
)
FOLLOWUP = (
    "A late tray adds 10 items to the previous order. Reuse count to update the total and pack to "
    "receive the new delivery and count the cartons using my earlier decision. End with BATCH-B=N "
    "using the numeric carton count. Use the supplied data only."
)


class AntigravityWorkflow(unittest.TestCase):
    live = False

    def setUp(self):
        if self.live:
            root = Path(tempfile.mkdtemp(prefix="orchestra-shipping-"))
            print(f"Live scenario directory {root}", flush=True)
        else:
            temp = tempfile.TemporaryDirectory(prefix="orchestra-shipping-")
            self.addCleanup(temp.cleanup)
            root = Path(temp.name)
        self.work = root / "workspace"
        self.work.mkdir()
        self.env = dict(os.environ, ORCHESTRA_HOME=str(root / "runs"), ORCHESTRA_CODEX_BIN=str(root / "no-codex"))
        if not self.live:
            self.fixture = root / "fixture"
            self.fixture.mkdir()
            binary = root / "agy"
            shutil.copyfile(ROOT / "tests/fixtures/agy_shipping.py", binary)
            binary.chmod(0o700)
            self.env.update(ORCHESTRA_AGY_BIN=str(binary), SHIPPING_FIXTURE_STATE=str(self.fixture))

    def cli(self, *args, succeeds=True):
        with subprocess.Popen([str(CLI), *args], cwd=self.work, env=self.env, text=True,
                              stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE) as child:
            try:
                stdout, stderr = child.communicate(timeout=600 if self.live else 20)
            except subprocess.TimeoutExpired:
                child.send_signal(signal.SIGINT)
                child.communicate(timeout=15)
                self.fail(f"Timed out waiting for {args[0]}")
        self.assertEqual(child.returncode == 0, succeeds, (stdout, stderr))
        return stdout

    def status(self):
        return json.loads(self.cli("status", "--json"))

    def test_two_assignments(self):
        self.cli("start", "--backend", "agy", "--workers", "2", "--batch", GOAL)
        state = self.status()
        self.assertEqual((state["backend"], state["phase"], state["team_size"]), ("agy", "waiting", 2))
        self.assertEqual(set(state["workers"]), {"count", "pack"})
        actors = {name: worker["thread"] for name, worker in state["workers"].items()}
        actors["lead"] = state["lead"]["thread"]
        self.assertTrue(all(actors.values()))
        self.assertEqual(len(set(actors.values())), 3)
        children = {child for e in state["events"] if e["kind"] == "subagent" and e["actor"] == "count"
                    for child in e["detail"].get("receiver_thread_ids", [])}
        self.assertTrue(children and children.isdisjoint(actors.values()), "Missing a distinct native child ID")
        view = self.cli("worker", "count", "--run", state["id"], "--watch")
        self.assertTrue(any(child in view for child in children), "Worker view omitted the child conversation")
        run = state["id"]
        self.cli("resume", run, "--batch")
        self.cli("answer", run, state["questions"][-1]["id"], "Use 8 items per carton.", "--batch")
        first = self.status()
        self.assertNotEqual(first.get("acceptance_status"), "incomplete", first["result"])
        self.assertRegex(first["result"], r"(?i)BATCH-A\s*=\s*6\b")
        self.cli("followup", run, FOLLOWUP, "--batch")
        final = self.status()
        self.assertEqual((final["id"], final["phase"], final["error"]), (run, "done", None))
        self.assertNotEqual(final.get("acceptance_status"), "incomplete", final["result"])
        self.assertEqual(final["goals"], [GOAL, FOLLOWUP])
        self.assertEqual(final["workers"], state["workers"])
        self.assertEqual(final["lead"]["thread"], actors["lead"])
        self.assertEqual(final["tasks"][:len(first["tasks"])], first["tasks"])
        self.assertRegex(final["result"], r"(?i)BATCH-B\s*=\s*8\b")
        for assignment, quantity in ((1, 47), (2, 57)):
            tasks = [t for t in final["tasks"] if t["assignment"] == assignment]
            counts = {t["id"] for t in tasks if t["worker"] == "count" and re.search(
                rf"\b{quantity}\b", json.dumps(t["result"]))}
            self.assertTrue(any(t["worker"] == "pack" and counts.intersection(t["inputs"]) for t in tasks))

    def test_retry_resumes_failed_worker_and_retains_source_delivery(self):
        (self.fixture / "fail-pack").touch()
        self.cli("start", "--backend", "agy", "--workers", "2", "--batch", GOAL, succeeds=False)
        failed = self.status()
        self.assertEqual([t["status"] for t in failed["tasks"]], ["done", "error"])
        self.cli("resume", failed["id"], "--batch", succeeds=False)
        self.cli("resume", failed["id"], "--retry", "--batch")
        restored = self.status()
        self.assertEqual((restored["phase"], restored["error"]), ("waiting", None))
        self.assertEqual(restored["tasks"][0], failed["tasks"][0])
        self.assertEqual(restored["workers"], failed["workers"])


if __name__ == "__main__":
    if "--live" in sys.argv:
        AntigravityWorkflow.live = True
        sys.argv[sys.argv.index("--live")] = "AntigravityWorkflow.test_two_assignments"
    unittest.main()
