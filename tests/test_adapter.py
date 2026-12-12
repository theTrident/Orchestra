import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from orchestra_core.backend import Codex
from orchestra_core.store import WorkflowError


# A real subprocess implementing just the documented exec JSONL interface.
STUB = '''#!/usr/bin/env python3
import json, os, sys
from pathlib import Path
args = sys.argv[1:]
prompt = sys.stdin.read()
schema = json.loads(Path(args[args.index("--output-schema")+1]).read_text())
with Path(os.environ["ORCHESTRA_TEST_TRACE"]).open("a") as stream:
    stream.write(json.dumps([args, prompt, schema, os.getcwd()]) + "\\n")
def emit(kind, **data):
    print(json.dumps(dict(type=kind, **data)), flush=True)
mode = os.environ.get("ORCHESTRA_TEST_STUB","ok")
if mode == "exit":
    sys.stderr.write("synthetic provider unavailable")
    sys.exit(3)
if mode != "missing-thread":
    thread = {"bad": 1} if mode == "invalid-thread-type" else ("wrong-id" if mode=="wrong-thread" else "thread-fixture")
    emit("thread.started", thread_id=thread)
emit("turn.started")
emit("item.completed", item={"type":"collab_tool_call","tool":"wait","status":"completed","receiver_thread_ids":["child-1"]})
if mode == "failed":
    emit("turn.failed", error={"message":"synthetic turn failed"})
    sys.exit(1)
if mode == "recovered":
    emit("error", message="synthetic transport reconnect")
if mode == "failed-before-completion":
    emit("turn.failed", error={"message":"synthetic terminal failure"})
reply = {"outcome":"done","summary":"Synthetic result","evidence":["2+2=4"]}
emit("item.completed", item={"type":"agent_message","text":"bad-json" if mode=="invalid" else json.dumps(reply)})
if mode != "truncated":
    emit("turn.completed")
if mode == "failed-after-completion":
    emit("turn.failed", error={"message":"synthetic terminal failure"})
if mode == "second-truncated":
    emit("turn.started")
'''


class Adapter(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        exe = self.root/"codex fixture"
        exe.write_text(STUB)
        exe.chmod(0o700)
        self.trace = self.root/"trace.jsonl"
        env = patch.dict(os.environ, {"ORCHESTRA_CODEX_BIN":str(exe), "ORCHESTRA_TEST_TRACE":str(self.trace)})
        env.start()
        self.addCleanup(env.stop)
        self.backend = Codex()
        self.events = []

    def call(self, thread=None):
        return self.backend.turn("worker", thread,
                                 dict(workspace=str(self.root), sandbox="read-only", instruction="literal $HOME"),
                                 lambda k,v: self.events.append((k,v)))

    def test_new_and_resumed_threads_use_stdout_events_and_stdin(self):
        self.assertEqual(self.call()["summary"], "Synthetic result")
        self.call("thread-fixture")
        first, second = [json.loads(line) for line in self.trace.read_text().splitlines()]
        self.assertEqual(first[0][0], "exec")
        self.assertNotIn("resume", first[0])
        self.assertEqual(second[0][0:2], ["exec", "resume"])
        self.assertEqual(second[0][-2:], ["thread-fixture", "-"])
        self.assertIn("literal $HOME", first[1])
        self.assertIn("role=worker", first[1])
        self.assertIn("outcome", first[2]["required"])
        self.assertEqual(first[3], str(self.root))
        self.assertIn('sandbox_mode="read-only"', first[0])
        self.assertIn(("thread","thread-fixture"), self.events)
        self.assertTrue(any(k=="subagent" and v["receiver_thread_ids"]==["child-1"] for k,v in self.events))

    def test_workspace_and_resource_paths_in_new_and_resumed_prompts(self):
        work = self.root / "sample checkout"
        work.mkdir()
        source = work / "@manifest"
        source.write_text("project data")
        external = self.root / "sibling input"
        external.write_text("shared data")
        resources = dict(read=[str(source), "@device", str(external)], write=[str(work)])
        context = dict(workspace=str(work), instruction="Keep the literal $HOME.", sandbox="read-only")
        for role, thread in (("worker", None), ("lead", "thread-fixture")):
            with self.subTest(role=role):
                data = dict(context, resources=resources) if role == "worker" else dict(
                    context, recalled={"T1": dict(resources=resources), "A1": dict(goal="Earlier task")})
                before = json.dumps(data)
                self.backend.turn(role, thread, data, lambda *_: None)
                _, prompt, _, cwd = json.loads(self.trace.read_text().splitlines()[-1])
                self.assertEqual(json.dumps(data), before)
                self.assertEqual(Path(cwd), work)
                self.assertNotIn(str(work), prompt)
                visible = json.loads(prompt.split("Turn context (JSON)\n", 1)[1])
                self.assertEqual(visible["workspace"], ".")
                self.assertEqual(visible["instruction"], context["instruction"])
                claims = (visible if role == "worker" else visible["recalled"]["T1"])["resources"]
                project_file, device, sibling = claims["read"]
                self.assertEqual((project_file, device, sibling), ("./@manifest", "@device", "../sibling input"))
                self.assertEqual((work / project_file).read_text(), "project data")
                self.assertEqual((work / sibling).read_text(), "shared data")
                self.assertEqual(claims["write"], ["."])

    def test_only_offered_evidence_enables_the_input_request_schema(self):
        data = dict(workspace=str(self.root), available_evidence={"T1": 2})
        self.backend.turn("worker", None, data, lambda *_: None)
        self.call("thread-fixture")
        first, second = [json.loads(line) for line in self.trace.read_text().splitlines()]
        self.assertIn("read_inputs", first[1])
        self.assertIn("references", first[2]["required"])
        self.assertIn("read_inputs", first[2]["properties"]["outcome"]["enum"])
        self.assertNotIn("references", second[2]["required"])
        self.assertNotIn("read_inputs", second[2]["properties"]["outcome"]["enum"])

    def test_nonzero_provider_error_is_visible(self):
        with patch.dict(os.environ, ORCHESTRA_TEST_STUB="exit"), self.assertRaisesRegex(WorkflowError,"provider unavailable"):
            self.call()

    def test_failed_turn_is_not_success(self):
        with patch.dict(os.environ, ORCHESTRA_TEST_STUB="failed"), self.assertRaisesRegex(WorkflowError,"turn failed"):
            self.call()

    def test_missing_final_event_rejected(self):
        with patch.dict(os.environ, ORCHESTRA_TEST_STUB="truncated"), self.assertRaises(WorkflowError):
            self.call()

    def test_missing_new_thread_id_rejected(self):
        with patch.dict(os.environ, ORCHESTRA_TEST_STUB="missing-thread"), self.assertRaises(WorkflowError):
            self.call()

    def test_mismatched_resume_id_rejected(self):
        with patch.dict(os.environ, ORCHESTRA_TEST_STUB="wrong-thread"), self.assertRaisesRegex(WorkflowError,"different thread"):
            self.call("thread-fixture")

    def test_invalid_structured_output_rejected(self):
        with patch.dict(os.environ, ORCHESTRA_TEST_STUB="invalid"), self.assertRaisesRegex(WorkflowError,"JSON"):
            self.call()

    def test_explicit_failure_wins_over_complete_output_and_zero_exit(self):
        for mode in ("failed-before-completion", "failed-after-completion"):
            with self.subTest(mode=mode), patch.dict(os.environ, ORCHESTRA_TEST_STUB=mode):
                with self.assertRaisesRegex(WorkflowError, "synthetic terminal failure"):
                    self.call()

    def test_later_unfinished_turn_cannot_reuse_prior_completion(self):
        with patch.dict(os.environ, ORCHESTRA_TEST_STUB="second-truncated"), self.assertRaises(WorkflowError):
            self.call()

    def test_transient_error_can_recover_in_same_turn(self):
        with patch.dict(os.environ, ORCHESTRA_TEST_STUB="recovered"):
            self.assertEqual(self.call()["outcome"], "done")

    def test_invalid_thread_type_is_never_saved_for_resume(self):
        with patch.dict(os.environ, ORCHESTRA_TEST_STUB="invalid-thread-type"), self.assertRaises(WorkflowError):
            self.call()
        self.assertFalse(any(kind == "thread" for kind, value in self.events))
