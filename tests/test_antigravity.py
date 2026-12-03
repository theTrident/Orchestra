"""Protocol boundary and provider-specific flag tests for Antigravity."""
import io
import json
import os
import shutil
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from orchestra_core.antigravity import Antigravity, agy_bin
from orchestra_core.store import WorkflowError


CONVERSATION = "conversation-1"
REPLY = {"outcome": "done", "summary": "Thirty crates.", "peer": "", "evidence": ["3 * 10 = 30"]}
INIT = {"event": "init", "conversation_id": CONVERSATION}
RESULT = {"event": "result", "result": {"conversation_id": CONVERSATION, "status": "SUCCESS",
                                       "structured_output": REPLY}}
STEP = {"event": "step_update", "step_update": {"conversation_id": CONVERSATION, "state": "DONE",
                                               "tool_info": {"name": "run_command",
                                                             "parameters": {"CommandLine": "printf 30"},
                                                             "output": "30"}}}


class AntigravityProtocol(unittest.TestCase):
    def read(self, events, thread=None, code=0, diagnostic=b""):
        lines = (json.dumps(value) if not isinstance(value, bytes) else value.decode() for value in events)
        process = SimpleNamespace(stdin=io.StringIO(), stdout=io.StringIO("\n".join(lines)), wait=lambda: code)
        return Antigravity._read(process, "Ship 30 crates.", thread, self.record, io.BytesIO(diagnostic))

    def setUp(self):
        self.events = []

    def record(self, kind, value):
        self.events.append((kind, value))

    def test_result_and_progress_belong_to_the_named_actor(self):
        substep = {"event": "step_update", "step_update": {"conversation_id": CONVERSATION, "state": "DONE",
                   "tool_name": "invoke_subagent", "subagent_info": {"subagents": [{"conversation_id": "child-1"}]}}}
        self.assertEqual(self.read([INIT, STEP, substep, RESULT], thread=CONVERSATION), REPLY)
        self.assertEqual(self.events[0], ("thread", CONVERSATION))
        self.assertIn(("activity", "Done  run_command  printf 30\n30"), self.events)
        self.assertIn(("subagent", {"tool": "invoke_subagent", "status": "done",
                                    "receiver_thread_ids": ["child-1"]}), self.events)

    def test_refuses_mismatched_or_ambiguous_session_ids(self):
        cases = [
            ([INIT, RESULT], "different-conversation"),
            ([dict(INIT, conversation_id="")], None),
            ([dict(INIT, conversation_id={})], None),
            ([INIT, INIT, RESULT], None),
            ([STEP, RESULT], None),
            ([INIT, dict(STEP, step_update=dict(STEP["step_update"], conversation_id="another")), RESULT], None),
            ([RESULT], CONVERSATION),
            ([INIT, dict(RESULT, result=dict(RESULT["result"], conversation_id="another"))], CONVERSATION),
        ]
        for stream, thread in cases:
            with self.subTest(stream=stream, thread=thread), self.assertRaisesRegex(WorkflowError, "conversation"):
                self.read(stream, thread)

    def test_no_partial_or_unstructured_success(self):
        for stream in ([INIT], [INIT, STEP], [INIT, RESULT, RESULT], [INIT, RESULT, STEP],
                       [INIT, {"event": "result", "result": dict(RESULT["result"], structured_output=None)}],
                       [INIT, {"event": "result", "result": []}], [None], [b"{"]):
            with self.subTest(stream=stream), self.assertRaises(WorkflowError):
                self.read(stream)

    def test_optional_step_metadata_cannot_corrupt_the_main_reply(self):
        malformed = dict(tool_info={"parameters": [], "error": True}, tool_name=["wrong"],
                         subagent_info={"subagents": [None, {"conversation_id": []}]})
        event = dict(STEP, step_update=dict(STEP["step_update"], **malformed))
        self.assertEqual(self.read([INIT, event, RESULT]), REPLY)
        self.assertEqual(self.events, [("thread", CONVERSATION)])

    def test_success_notices_identify_headless_denials_without_copying_raw_stderr(self):
        diagnostic = (b"warning: unrelated local log message\n"
                      b"example required the permission that headless mode cannot prompt for, "
                      b"so it was auto-denied. Local details: private-fixture-name\n")
        self.assertEqual(self.read([INIT, RESULT], diagnostic=diagnostic), REPLY)
        notice, = [value for kind, value in self.events if kind == "permission"]
        self.assertIn("denied", notice)
        self.assertNotIn("private-fixture-name", notice)
        self.events.clear()
        self.read([INIT, RESULT], diagnostic=b"info: startup complete\n")
        self.assertEqual(self.events, [("thread", CONVERSATION)])

    def test_terminal_provider_errors_and_failed_processes_retain_diagnostics(self):
        for status in ("ERROR", "INTERRUPTED", "CANCELED", "WAITING", "INVALID", "RUNNING"):
            event = {"event": "result", "result": {"status": status, "error": "Synthetic stop"}}
            with self.subTest(status=status), self.assertRaisesRegex(WorkflowError, "Synthetic stop"):
                self.read([event])
        with self.assertRaisesRegex(WorkflowError, "authentication required"):
            self.read([], code=2, diagnostic=b"authentication required")
        with self.assertRaisesRegex(WorkflowError, "exit 3"):
            self.read([INIT, RESULT], code=3)

    def test_arguments_preserve_native_permissions_and_resume_only_the_named_thread(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "reply schema.json"
            with patch.dict(os.environ, ORCHESTRA_AGY_BIN=shutil.which("true")):
                driver = Antigravity()
            cmd = driver._command(None, {}, path)
            self.assertIn("--sandbox", cmd)
            self.assertIn("--disable-slash-commands", cmd)
            self.assertNotIn("--dangerously-skip-permissions", cmd)
            self.assertNotIn("--continue", cmd)
            self.assertNotIn("--conversation", cmd)
            self.assertEqual(cmd[cmd.index("--json-schema") + 1], str(path))
            self.assertEqual(cmd[cmd.index("--input-format") + 1], "stream-json")
            self.assertEqual(cmd[cmd.index("--output-format") + 1], "stream-json")
            resume = driver._command(CONVERSATION, {}, path)
            self.assertEqual(resume[resume.index("--conversation") + 1], CONVERSATION)

            for options in ({"sandbox": "read-only"}, {"sandbox": "workspace-write"}, {"team_size": 0}):
                with self.subTest(options=options), self.assertRaises(WorkflowError):
                    driver._command(None, options, path)

    def test_missing_configured_binary_reports_how_to_select_it(self):
        with patch.dict(os.environ, ORCHESTRA_AGY_BIN="/nonexistent/test-fixture/agy"), self.assertRaisesRegex(
                WorkflowError, "ORCHESTRA_AGY_BIN"):
            agy_bin()
