import json
import os
from pathlib import Path
import shutil
import signal
import subprocess
import tempfile
import time
import unittest

ROOT = Path(__file__).resolve().parents[1]
CLI = str(ROOT / "orchestra")


class ProcessRecovery(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.work = Path(temp.name)
        self.records = self.work / "state"
        fixture = self.work / "codex"
        shutil.copyfile(ROOT / "tests/fixtures/codex_wait.py", fixture)
        fixture.chmod(0o700)
        self.env = dict(os.environ, ORCHESTRA_HOME=str(self.records), ORCHESTRA_CODEX_BIN=str(fixture),
                        PYTHONDONTWRITEBYTECODE="1")

    def run_cli(self, *args):
        return subprocess.run([CLI, *args], cwd=self.work, env=self.env, text=True, capture_output=True, timeout=10)

    def test_solo_run_answers_and_resumes_with_one_thread(self):
        def run(*args):
            reply = self.run_cli(*args)
            self.assertEqual(reply.returncode, 0, reply.stderr)
        run("start", "Review a sample", "--solo", "--batch")
        path, = self.records.glob("*/state.json")
        state = json.loads(path.read_text())
        self.assertEqual((state["phase"], state["team_size"]), ("waiting", 0))
        run("answer", state["id"], "Q1", "Blue", "--batch")
        run("followup", state["id"], "Check the second sample", "--batch")
        final = json.loads(path.read_text())
        self.assertEqual((final["result"], final["workers"], final["tasks"]), ("Solo receipt", {}, []))
        calls = [json.loads(line) for line in (self.work/"turns.jsonl").read_text().splitlines()]
        self.assertEqual([(c["role"], c["resumed"]) for c in calls], [("lead", False), ("lead", True), ("lead", True)])

    def test_interactive_solo_shortcut_starts_a_reusable_lead(self):
        reply = subprocess.run([CLI], input="/solo Review a sample\n1\n/quit\n", cwd=self.work, env=self.env,
                               text=True, capture_output=True, timeout=10)
        self.assertEqual(reply.returncode, 0, reply.stderr)
        state = json.loads(next(self.records.glob("*/state.json")).read_text())
        self.assertEqual((state["goals"], state["team_size"], state["result"]), (["Review a sample"], 0, "Solo receipt"))
        self.assertEqual((state["lead"]["thread"], state["workers"]), ("fixture-lead", {}))

    def start(self, *args):
        # Closing a driver's output must not leave the fixture holding the test runner's pipes.
        proc = subprocess.Popen([CLI, *args], cwd=self.work, env=self.env, stdout=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL)
        def cleanup():
            if proc.poll() is None:
                proc.kill()
            proc.wait(timeout=5)
        self.addCleanup(cleanup)
        return proc

    def wait_for(self, condition):
        deadline = time.monotonic() + 6
        while time.monotonic() < deadline:
            value = condition()
            if value:
                return value
            time.sleep(0.025)
        self.fail("timed out waiting for the synthetic worker or its run lock")

    def parked_run(self):
        proc = self.start("start", "Two synthetic asynchronous deliveries", "--batch")
        waiting = self.work / "waiting"
        self.wait_for(waiting.is_file)
        self.addCleanup((self.work / "release").touch)
        statefile, = self.records.glob("*/state.json")
        def checkpoint():
            state = json.loads(statefile.read_text())
            statuses = [t["status"] for t in state["tasks"]]
            # The worker can create its ready file before the driver records its thread ID.
            if statuses == ["done", "running"] and all(worker["thread"] for worker in state["workers"].values()):
                return state
        return proc, self.wait_for(checkpoint)

    def check_retry(self, checkpoint):
        run_id = checkpoint["id"]
        (self.work / "release").touch()
        result = self.run_cli("resume", run_id, "--retry", "--batch")
        self.assertEqual(result.returncode, 0, result.stderr)
        state = json.loads(self.run_cli("status", run_id, "--json").stdout)
        self.assertEqual(state["phase"], "done")
        self.assertEqual(state["tasks"][0], checkpoint["tasks"][0])
        self.assertEqual(state["workers"], checkpoint["workers"])
        calls = [json.loads(line) for line in (self.work / "turns.jsonl").read_text().splitlines()]
        self.assertEqual([c["resumed"] for c in calls if c["role"] == "fast"], [False])
        self.assertEqual([c["resumed"] for c in calls if c["role"] == "slow"], [False, True])

    def test_hard_kill_keeps_run_locked_while_orphan_worker_is_active(self):
        proc, checkpoint = self.parked_run()
        proc.kill()
        proc.wait(timeout=3)
        run_id = checkpoint["id"]
        blocked = self.run_cli("resume", run_id, "--batch")
        self.assertNotEqual(blocked.returncode, 0)
        self.assertIn("active", blocked.stderr)
        self.assertEqual(json.loads(self.run_cli("status", run_id, "--json").stdout)["tasks"], checkpoint["tasks"])
        (self.work / "release").touch()
        def retry_required():
            attempt = self.run_cli("resume", run_id, "--batch")
            return "retry" in attempt.stderr and "active" not in attempt.stderr
        self.wait_for(retry_required)
        self.check_retry(checkpoint)

    def test_hangup_stops_worker_that_ignores_first_termination_and_resumes(self):
        (self.work / "ignore-term").touch()
        proc, checkpoint = self.parked_run()
        proc.send_signal(signal.SIGHUP)
        self.assertEqual(proc.wait(timeout=7), 130)
        self.check_retry(checkpoint)

    def test_parallel_conflicting_answers_commit_one_decision(self):
        result = self.run_cli("demo", "--batch")
        self.assertEqual(result.returncode, 0, result.stderr)
        run_id = next(self.records.glob("*/state.json")).parent.name
        answers = [self.start("answer", run_id, "Q1", str(i), "--batch") for i in (1, 2)]
        self.assertEqual(sorted(proc.wait(timeout=6) for proc in answers), [0, 1])
        state = json.loads(self.run_cli("status", run_id, "--json").stdout)
        self.assertEqual(state["phase"], "done")
        self.assertEqual(sum(e["kind"] == "decision" for e in state["events"]), 1)
        self.assertEqual(len(state["tasks"]), 4)
        self.assertEqual(state["questions"][0]["answer"], state["questions"][0]["options"][
            0 if answers[0].returncode == 0 else 1])

    def test_partial_delivery_does_not_reach_the_lead_or_replay_its_sibling(self):
        (self.work / "release").touch()
        partial = self.work / "partial-delivery"
        partial.touch()
        start = self.run_cli("start", "Retry an incomplete upstream delivery", "--batch")
        self.assertNotEqual(start.returncode, 0)
        self.assertIn("delivery", start.stderr)
        run_id = next(self.records.glob("*/state.json")).parent.name
        checkpoint = json.loads(self.run_cli("status", run_id, "--json").stdout)
        self.assertEqual([t["status"] for t in checkpoint["tasks"]], ["done", "error"])
        self.assertIsNone(checkpoint["tasks"][1]["result"])
        self.assertEqual(sum(e["kind"] == "lead" for e in checkpoint["events"]), 1)
        self.assertIn("retry", self.run_cli("resume", run_id, "--batch").stderr)
        partial.unlink()
        self.check_retry(checkpoint)
