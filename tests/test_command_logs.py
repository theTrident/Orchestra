#!/usr/bin/env python3
"""Exercise command log retention and inspection with local provider processes."""
import json
import os
from pathlib import Path
import re
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import unittest


CLI = Path(__file__).resolve().parents[1] / "orchestra"
BUILD = """import py_compile
import sys

try:
    py_compile.compile(sys.argv[1] + '.py', doraise=True)
except py_compile.PyCompileError as error:
    print('\\x1b[31mCompiler diagnostics\\x1b[0m')
    print(error)
    print('Remaining work cancelled.\\n' * 250)
    print('BUILD STOPPED')
    sys.exit(1)
"""


def emit(**event):
    print(json.dumps(event), flush=True)


def scripted_provider(provider):
    incoming = sys.stdin.read()
    if provider == "agy":
        incoming = json.loads(incoming)["message"]["content"]
    ctx = json.loads(incoming.split("\nTurn context (JSON)\n", 1)[1])
    worker = ctx.get("worker")
    session = (worker or "lead") + "-session"
    with Path("turns").open("a") as record:
        record.write(session + "\n")
    if provider == "codex":
        emit(type="thread.started", thread_id=session)
    else:
        emit(event="init", conversation_id=session)
    if worker:
        proc = subprocess.run([sys.executable, "build.py", worker], stdout=subprocess.PIPE,
                              stderr=subprocess.STDOUT, text=True, timeout=5)
        assert proc.returncode == 1, proc.stdout
        command = "python build.py " + worker
        if provider == "codex":
            emit(type="item.completed", item=dict(type="command_execution", command=command,
                                                  exit_code=proc.returncode, aggregated_output=proc.stdout))
        else:
            file_tool = dict(name="view_file", output="Private file preview" + "x" * 5000)
            emit(event="step_update", step_update=dict(conversation_id=session, state="DONE", tool_info=file_tool))
            tool = dict(name="run_command", parameters=dict(CommandLine=command), output=proc.stdout)
            emit(event="step_update", step_update=dict(conversation_id=session, state="ERROR", tool_info=tool))
        reply = dict(outcome="done", summary="Recorded the failed build", evidence=[])
    elif not ctx["tasks"]:
        jobs = [dict(worker=name, instruction="Compile the module", inputs=[]) for name in ("parser", "index")]
        reply = dict(action="delegate", message="Check both builds", jobs=jobs, options=[], recommendation="")
    else:
        reply = dict(action="ask", message="Review the two diagnostics?", options=["Review", "Stop"],
                     jobs=[], recommendation="")
    if provider == "codex":
        emit(type="item.completed", item=dict(type="agent_message", text=json.dumps(reply)))
        emit(type="turn.completed")
    else:
        emit(event="result", result=dict(conversation_id=session, status="SUCCESS", structured_output=reply))


class CommandLogCLI(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.runs = self.root / "runs"
        self.env = dict(os.environ, ORCHESTRA_HOME=str(self.runs))
        for backend in ("codex", "agy"):
            exe = self.root / backend
            shutil.copyfile(__file__, exe)
            exe.chmod(0o700)
            self.env[f"ORCHESTRA_{backend.upper()}_BIN"] = str(exe)
        (self.root / "build.py").write_text(BUILD)
        for name in ("parser", "index"):
            (self.root / (name + ".py")).write_text("def BROKEN_" + name + "(:\n")

    def cli(self, *args, ok=True, stdin=None):
        result = subprocess.run([str(CLI), *args], input=stdin or "", cwd=self.root,
                                env=self.env, capture_output=True, text=True, timeout=20)
        self.assertEqual(result.returncode == 0, ok, result.stdout + result.stderr)
        return result.stdout + result.stderr

    def start(self, *options):
        output = self.cli("start", *options, "--batch", "--worker", "parser=codex", "--worker", "index=agy",
                          "Collect both build diagnostics")
        return re.search(r"Run ID  ([0-9a-f]{12})", output)[1]

    def test_logs_recover_compiler_diagnostics_and_respect_task_scope(self):
        run = self.start("--keep-command-logs")
        snapshot, = self.runs.rglob("state.json")
        before = snapshot.read_bytes(), snapshot.stat().st_mtime_ns, (self.root / "turns").read_bytes()
        for task, name, other in (("T1", "parser", "T2"), ("T2", "index", "T1")):
            with self.subTest(task=task):
                marker = "BROKEN_" + name
                preview = self.cli("worker", task, "--run", run)
                self.assertIn("BUILD STOPPED", preview)
                self.assertNotIn(marker, preview)
                listing = self.cli("logs", task, "--run", run)
                log, = set(re.findall(r"\b[0-9a-f]{12}\b", listing)) - {run}
                self.assertNotIn(marker, listing)
                full = self.cli("logs", task, log, "--run", run)
                self.assertIn(marker, full)
                self.assertIn("Compiler diagnostics", full)
                self.assertNotIn("\x1b", full)
                self.assertIn("SyntaxError", full)
                self.assertIn("BUILD STOPPED", full)
                self.assertNotIn(log, self.cli("logs", other, "--run", run))
                self.assertNotIn(marker, self.cli("logs", other, log, "--run", run, ok=False))
                self.assertNotIn(marker, self.cli("report", run))
                self.assertNotIn(marker, self.cli("status", run, "--json"))
                slash = self.cli("resume", run, "--interactive", stdin=f"/logs {task}\n/logs {task} {log}\n/quit\n")
                self.assertIn(log, slash)
                self.assertIn(marker, slash)
        self.assertEqual(before, (snapshot.read_bytes(), snapshot.stat().st_mtime_ns, (self.root / "turns").read_bytes()))

    def test_default_run_keeps_only_the_activity_preview(self):
        run = self.start()
        for task, name in (("T1", "parser"), ("T2", "index")):
            preview = self.cli("worker", task, "--run", run)
            self.assertIn("BUILD STOPPED", preview)
            self.assertNotIn("BROKEN_" + name, preview)
            self.assertIn("--keep-command-logs", self.cli("logs", task, "--run", run, ok=False))
        for path in self.runs.rglob("*"):
            if path.is_file():
                self.assertNotIn(b"BROKEN_", path.read_bytes(), path)

    def test_next_driver_cleans_up_a_writer_killed_during_publication(self):
        from orchestra_core.command_logs import save_output

        run = self.start("--keep-command-logs")
        directory = next(self.runs.rglob("state.json")).parent
        for i in range(30):
            save_output(directory, "T1", f"Compile {i}", "Compiled")
        writer = """
import os, signal, sys
from unittest.mock import patch
from orchestra_core.command_logs import save_output
from orchestra_core.store import Store
store = Store()
run_id, stage = sys.argv[1:]
link = os.link
def interrupt(source, destination):
    if stage == "published":
        link(source, destination)
    os.kill(os.getpid(), signal.SIGKILL)
with store.lock(run_id), patch("orchestra_core.command_logs.os.link", interrupt):
    save_output(store.directory(run_id), "T1", "Compile again", "Interrupted output")
"""
        for stage in ("unpublished", "published"):
            with self.subTest(stage=stage):
                killed = subprocess.run([sys.executable, "-B", "-c", writer, run, stage],
                                        cwd=CLI.parent, env=self.env, capture_output=True, timeout=10)
                self.assertEqual(killed.returncode, -signal.SIGKILL, killed.stderr)
                self.cli("logs", "T1", "--run", run)
                self.assertEqual(len(list(directory.glob(".command-log-*.pending"))), 1)
                self.assertEqual(len(list(directory.glob("command-*.log"))), 32 + (stage == "published"))
                self.cli("resume", run, "--batch")
                self.assertFalse(list(directory.glob(".command-log-*.pending")))
                self.assertEqual(len(list(directory.glob("command-*.log"))), 32)


class CommandLogStorage(unittest.TestCase):
    def test_retention_is_per_run_and_large_output_preserves_both_ends(self):
        from orchestra_core.command_logs import save_output, view_logs
        from orchestra_core.store import WorkflowError

        with tempfile.TemporaryDirectory() as temp:
            directory = Path(temp)
            expired = save_output(directory, "T1", "Old command", "Old output")
            os.utime(next(directory.iterdir()), (100, 100))
            for i in range(31):
                save_output(directory, "T2", f"Compile unit {i}", "Compiled")
            log = save_output(directory, "T1", "Compiler", "FIRST\n" + "\U0001f4c4" * 70000 + "\nLAST")
            self.assertEqual(len(list(directory.iterdir())), 32)
            self.assertEqual(stat.S_IMODE(next(directory.glob("*" + log + ".log")).stat().st_mode), 0o600)
            self.assertNotIn(expired, view_logs(directory, "T1"))
            with self.assertRaises(WorkflowError):
                view_logs(directory, "T1", expired)
            output = view_logs(directory, "T1", log).split("\n", 1)[1]
            self.assertTrue(output.startswith("FIRST\n") and output.endswith("\nLAST"))
            self.assertLessEqual(len(output), 65536)
            self.assertIn("omitted", output.lower())

    def test_inspection_only_reads_regular_log_files(self):
        from orchestra_core.command_logs import view_logs
        from orchestra_core.store import WorkflowError

        with tempfile.TemporaryDirectory() as temp:
            directory = Path(temp)
            run = directory / "run"
            run.mkdir()
            private = directory / "private"
            private.write_text("A different file")
            symlink = "000000000001"
            fifo = "000000000002"
            (run / f"command-T1-{symlink}.log").symlink_to(private)
            os.mkfifo(run / f"command-T1-{fifo}.log")
            for log in (symlink, fifo, "../private"):
                with self.subTest(log=log), self.assertRaises(WorkflowError):
                    view_logs(run, "T1", log)
            listing = view_logs(run, "T1")
            self.assertNotIn(symlink, listing)
            self.assertNotIn(fifo, listing)


if __name__ == "__main__":
    name = Path(sys.argv[0]).name
    if name in ("codex", "agy"):
        scripted_provider(name)
    else:
        unittest.main()
