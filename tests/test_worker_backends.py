#!/usr/bin/env python3
"""Drive independent Codex and Antigravity session protocols through the public CLI."""
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

CLI = Path(__file__).resolve().parents[1] / "orchestra"
CHECK = "Manifest contains twelve items"
NOTICE_TEXT = "Check the unit before signing."


def delivery(summary, **fields):
    return dict(outcome="done", summary=summary, evidence=[summary], **fields)


def provider_reply(ctx, actor):
    if actor == "lead":
        if ctx["tasks"]:
            return dict(action="finish", message="Manifest verified", jobs=[], options=[], recommendation="")
        writer = dict(worker="writer", instruction="Write the manifest", inputs=[],
                      resources=dict(read=[], write=["manifest.txt"]),
                      acceptance=[dict(criterion=CHECK, files=["manifest.txt"], decisions=[])])
        reviewer = dict(worker="reviewer", instruction="Independently review the manifest", inputs=["@writer"],
                        resources=dict(read=["manifest.txt"], write=[]), verify_outputs_of=["writer"])
        return dict(action="delegate", message="Prepare the manifest", jobs=[writer, reviewer],
                    options=[], recommendation="")
    manifest = Path("manifest.txt")
    if actor == "writer":
        if "peer_request" in ctx:
            assert ctx["peer_request"]["requester"] == "reviewer"
            return delivery("The unit is items")
        manifest.write_text("12\n")
        return delivery("Published twelve", notices=[dict(recipient="reviewer", text=NOTICE_TEXT)])
    upstream, = ctx["inputs"]
    assert upstream["worker"] == "writer" and upstream["result"]["summary"] == "Published twelve"
    assert "notices" not in upstream["result"]
    if not ctx["peer_replies"]:
        notice, = ctx["notices"]
        assert (notice["sender"], notice["source_task"], notice["text"]) == ("writer", upstream["id"], NOTICE_TEXT)
        return dict(outcome="ask_peer", peer="writer", summary="What is the unit?", evidence=[])
    assert not ctx.get("notices")
    answer, = ctx["peer_replies"]
    assert answer["result"]["summary"] == "The unit is items"
    assert manifest.read_text() == "12\n"
    return delivery("Verified twelve items", checks=[dict(criterion=CHECK, outcome="pass", observation="Read 12")])


def run_fake_cli(backend):
    args = sys.argv[1:]
    if backend == "codex":
        prompt = sys.stdin.read()
        resumed = args[-2] if "resume" in args else None
    else:
        prompt = json.loads(sys.stdin.readline())["message"]["content"]
        resumed = args[args.index("--conversation") + 1] if "--conversation" in args else None
    ctx = json.loads(prompt.split("\nTurn context (JSON)\n", 1)[1])
    actor = ctx.get("worker", "lead")
    session = "lead-session" if actor == "lead" else "shared-spelling"
    with Path(os.environ["ROUTING_LOG"]).open("a") as stream:
        stream.write(json.dumps([backend, actor, resumed]) + "\n")
    if backend == "codex":
        print(json.dumps(dict(type="thread.started", thread_id=session)), flush=True)
        reply = provider_reply(ctx, actor)
        print(json.dumps(dict(type="item.completed", item=dict(type="agent_message", text=json.dumps(reply)))))
        turns = 2 if resumed else 1
        print(json.dumps(dict(type="turn.completed", usage=dict(input_tokens=100 * turns,
                         cached_input_tokens=50 * turns, output_tokens=10 * turns, reasoning_output_tokens=3 * turns))))
    else:
        print(json.dumps(dict(event="init", conversation_id=session)), flush=True)
        fail_once = Path(os.environ["ROUTING_LOG"]).with_name("outage")
        if fail_once.exists():
            fail_once.unlink()
            print(json.dumps(dict(event="result", result=dict(status="ERROR", error="Synthetic outage"))))
            return
        reply = provider_reply(ctx, actor)
        print(json.dumps(dict(event="step_update", step_update=dict(conversation_id=session, state="DONE",
                              usage=dict(input_tokens=12, output_tokens=4)))))
        print(json.dumps(dict(event="result", result=dict(conversation_id=session, status="SUCCESS",
                                                          usage=dict(input_tokens=12, output_tokens=4,
                                                                     cache_read_tokens=10, thinking_tokens=2),
                                                          structured_output=reply))))


class WorkerBackends(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.log = self.root / "turns.jsonl"
        self.env = dict(os.environ, ORCHESTRA_HOME=str(self.root / "runs"), ROUTING_LOG=str(self.log))
        for backend in ("codex", "agy"):
            stub = self.root / backend
            shutil.copyfile(__file__, stub)
            stub.chmod(0o700)
            self.env[f"ORCHESTRA_{backend.upper()}_BIN"] = str(stub)

    def cli(self, *args, success=True):
        result = subprocess.run([str(CLI), *args], cwd=self.root, env=self.env, stdin=subprocess.DEVNULL,
                                capture_output=True, text=True, timeout=20)
        self.assertEqual(result.returncode == 0, success, result.stdout + result.stderr)
        return result.stdout if success else result.stderr

    def start(self, reviewer):
        return self.cli("start", "--worker", "writer=codex", "--worker", "reviewer=" + reviewer,
                        "--batch", "Prepare and review a manifest", success=False)

    def test_cross_provider_review_resumes_and_returns_to_writer(self):
        (self.root / "outage").touch()
        self.start("agy")
        failed = json.loads(self.cli("status", "--json"))
        self.assertIn("Synthetic outage", failed["error"])
        pending, = failed["worker_notices"]
        self.assertFalse(pending["received"])
        self.cli("resume", failed["id"], "--retry", "--batch")
        state = json.loads(self.cli("status", "--json"))
        self.assertEqual(state["phase"], "done")
        received, = state["worker_notices"]
        self.assertEqual(received["id"], pending["id"])
        self.assertTrue(received["received"])
        self.assertEqual(state["worker_backends"], {"writer": "codex", "reviewer": "agy"})
        writer, reviewer = state["tasks"]
        self.assertEqual(writer, failed["tasks"][0])
        self.assertEqual(reviewer["inputs"], [writer["id"]])
        receipt, = reviewer["verification"]
        self.assertEqual((receipt["criterion"], receipt["outcome"]), (CHECK, "pass"))
        self.assertEqual(receipt["files"], {"manifest.txt": hashlib.sha256(b"12\n").hexdigest()})
        self.assertEqual([json.loads(line) for line in self.log.read_text().splitlines()], [
            ["codex", "lead", None], ["codex", "writer", None], ["agy", "reviewer", None],
            ["agy", "reviewer", "shared-spelling"], ["codex", "writer", "shared-spelling"],
            ["agy", "reviewer", "shared-spelling"], ["codex", "lead", "lead-session"],
        ])
        calls = self.log.read_bytes()
        report = json.loads(self.cli("usage", failed["id"], "--json"))
        self.assertIn("Worker reviewer", self.cli("usage"))
        self.assertEqual(self.log.read_bytes(), calls)
        self.assertEqual(json.loads(self.cli("status", "--json")), state)
        total = report["total"]
        self.assertEqual((total["reported_turns"], total["turns"]), (6, 7))
        self.assertEqual((total["input_tokens"], total["cached_input_tokens"]), (424, 220))
        self.assertEqual((total["output_tokens"], total["reasoning_output_tokens"]), (48, 16))
        self.assertGreater(total["prompt_bytes"], 0)
        self.assertEqual({r["actor"]: r["input_tokens"] for r in report["actors"]},
                         {"lead": 200, "writer": 200, "reviewer": 24})

    def test_same_provider_still_rejects_shared_session(self):
        self.start("codex")
        state = json.loads(self.cli("status", "--json"))
        self.assertIn("another team member", state["error"])

    def test_saved_team_size_is_checked_before_any_new_turn(self):
        (self.root / "outage").touch()
        self.start("agy")
        saved = json.loads(self.cli("status", "--json"))
        run = saved["id"]
        calls = self.log.read_bytes()
        for args in (("--solo", "resume", run, "--retry"), ("--workers", "1", "resume", run, "--retry"),
                     ("--solo", "answer", run, "Q1", "Yes"), ("--solo", "followup", run, "Repeat")):
            with self.subTest(args=args):
                self.assertIn("saved team size", self.cli(*args, "--batch", success=False))
                self.assertEqual(self.log.read_bytes(), calls)
                self.assertEqual(json.loads(self.cli("status", "--json")), saved)
        self.cli("--workers", "2", "resume", run, "--retry", "--batch")
        self.assertEqual(json.loads(self.cli("status", "--json"))["phase"], "done")

    def test_rejects_explicit_codex_sandbox_before_starting_a_google_worker_team(self):
        message = self.cli("start", "--backend", "codex", "--worker", "reviewer=agy", "--sandbox", "read-only",
                           "--batch", "Review a manifest", success=False)
        self.assertIn("cannot enforce", message)
        self.assertFalse(self.log.exists())
        self.assertEqual(list((self.root / "runs").rglob("state.json")), [])


if __name__ == "__main__":
    name = Path(sys.argv[0]).name
    if name in ("codex", "agy"):
        run_fake_cli(name)
    else:
        unittest.main()
