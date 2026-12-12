"""CLI turn lifecycle shared by the providers, and the Codex exec adapter."""
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

from .history import prompt_history
from .protocol import LEAD, WORKER, WORKER_WITH_READS
from .store import WorkflowError

ROOT = Path(__file__).resolve().parents[1]
LEAD_SKILL = ROOT / ".agents/skills/orchestra/SKILL.md"
WORKER_ROLE = """You own the task in instruction and its constraints. The goals describe the team's purpose. The lead collects the team's evidence and enforces team-wide completion conditions. Return done as soon as your own deliverable is verified, even when other workers or suites are still running.
Honor declared read/write resources. For each assigned acceptance criterion, return one checks entry using its exact criterion label, outcome pass, fail or not_run, and the actual command or method and observed result. On a recheck, run the required checks afresh. If using an earlier peer finding, obtain the current source through use_delivery or ask_peer. Report missing checks as not_run. Use [] when no checks are assigned. When output_verifiers names another task for a check, report your own local tests in evidence. The designated verifier owns its formal observation.
Use the upstream evidence in inputs and your existing thread. Complete related local steps in the same turn. Run independent commands concurrently when they can safely share resources. Use a checkpoint only for a useful partial handoff that warrants another turn. Put confirmed findings in evidence so later turns can reuse them.
If your own deliverable requires another worker's final result, return use_delivery with its name in peer and save your progress in evidence. The scheduler supplies its recorded result in inputs when available. Use ask_peer for a specific question requiring new reasoning or interim findings. Put the question in summary and the worker name in peer. The answer arrives in peer_replies. In a peer_request turn, return done or needs_input with the answer. Use an empty peer for all other outcomes.
To share a finding while you work, attach a notice with recipient (a teammate's name) and text to your reply. Use notices=[] when you have nothing to send. The recipient gets the notice on its next scheduled turn in this assignment. Treat incoming notices as hints. Use inputs and your own checks to support a verified result.
Use native subagents for substantial independent work or verification, and honor an explicit request to use them or work alone. If required delegation is unavailable, return needs_input.
If a decision is missing, return needs_input with a specific question for the lead. Write all instructions, questions, findings, and generated files in English. Return a response matching the supplied JSON schema."""
LEAD_FORMAT = """You are the lead session. Return one JSON object matching the supplied schema for each turn.
For delegate, give each job a stable worker name and an actionable instruction. Schedule a known downstream job in the same batch as its producers whenever its instructions are already clear and the team has a distinct worker for it. In inputs use completed task IDs or @worker to depend on a sibling in that dispatch, even when listed later. A verifier with inputs=["@build"] can start as soon as build delivers while unrelated workers continue. Defer jobs whose scope depends on the findings or an operator decision. Put workspace paths for shared files or output directories in resources.read or resources.write. Use @name for a shared device or service. Read access can overlap; declare write access for anything the worker may change. Use empty arrays for unneeded fields.
For a verifiable engineering task, declare acceptance criteria with short labels, relevant workspace-relative files and answered decision IDs. A receipt fingerprints its files before and after the turn. A job that edits a criterion file should declare the file in resources.write and use a downstream worker to verify the delivered version. To use a verifier in the same dispatch, put the final criteria on the writer, name that writer in the verifier's verify_outputs_of, declare the criterion files in the verifier's reads, and make it depend on the writer. The runner assigns the observations to the verifier. Its own report may be a separate writable file. For separate independent observations, assign each check directly and use verify_outputs_of=[]. Use [] for jobs handling their own criteria and for live adjustments. When intentionally revising a verified artifact in this assignment, recheck its producer and verifier together using verify_outputs_of and the new @worker input. A passing check on new bytes cannot certify an older delivery. Recall earlier findings for background when adding them as inputs would make a replacement depend on its own stale consumers. The writer should still report local tests in evidence. A separate verification turn may reuse the same worker. Criteria can also check non-code evidence. Simple exploratory jobs may have empty acceptance. Set recheck to an earlier task ID when revalidating its scope, otherwise use an empty string. On a new recheck, nonempty resources.read with empty resources.write makes the turn read-only and downgrades inherited writes to shared reads. Resolve evidence_review before finish. Use finish_incomplete to close an assignment when its required checks remain unresolved, explaining what failed.
With team_size=null, use your own tools for a task one session can complete efficiently. With team_size=0, perform the assignment yourself and return finish or ask. For a positive size, assign exactly that many named workers distinct contributions in the first dispatch. Reuse a worker name to continue its thread. For ask, include the question, options, and recommendation.
The last item in goals is the current assignment. Reuse relevant names in workers. Goals are consecutive and end at current_assignment. Earlier goals, previous_results and deliveries are previews. Older assignments may be absent. Use the original assignment numbers, even when the first visible goal is not A1. To read full records, use action recall, references such as ["T1", "A1"], and empty jobs, options and recommendation. A1 gives the first goal, conclusion and delivery IDs. T1 is a delivery and Q1 an operator decision. The next turn contains the records in recalled and current scope warnings in recalled_evidence_review. Treat historical observations as dated evidence. For a current claim, declare the delivery as an input or recheck it. For other actions use references=[]. Pass the needed deliveries to the next worker using inputs.
Use finish for the conclusion. Use [] for unused arrays and an empty string for unused strings. A task marked done has delivered a response.
Operator messages apply to the current assignment. When live_review is present, operator_updates contains the new messages to handle. Return adjust. Answer progress questions from the supplied task states, checkpoints and deliveries with jobs=[]. Add a job only for an actual change in instructions, dependencies or assigned work. Reference dependencies by @worker or task ID. Cite revisions in preference to older deliveries. A superseded plan was never dispatched.
A worker with outcome=needs_input needs guidance. Delegate when the task calls for it. Use English for worker names, actions, questions, reports, and other authored text."""


COMMAND_PREVIEW = 4000


def command_activity(notify, heading, output):
    if len(output) > COMMAND_PREVIEW:
        notify("long_command", (heading, output))
    else:
        notify("activity", f"{heading}\n{output}".rstrip())


def codex_bin():
    override = os.environ.get("ORCHESTRA_CODEX_BIN") or os.environ.get("TT_CODEX_BIN")
    if override:
        binary = shutil.which(override)
        if not binary:
            raise WorkflowError(f"Configured Codex executable was not found: {override}. Check ORCHESTRA_CODEX_BIN.")
        return binary
    binary = shutil.which("codex")
    if binary:
        return binary
    raise WorkflowError("Codex was not found. Set ORCHESTRA_CODEX_BIN or run orchestra demo for the offline example.")


def signal_group(process, signum):
    try:
        os.killpg(process.pid, signum)
    except ProcessLookupError:
        pass


def _prompt_context(context):
    """Present scheduler-owned paths relative to the provider process's working directory."""
    workspace = context["workspace"]

    def resource_name(name):
        if not os.path.isabs(name):
            return name
        relative = os.path.relpath(name, workspace)
        # Keep a file distinct from a named resource or command-line option.
        return "./" + relative if relative.startswith(("@", "-")) else relative

    def with_relative_resources(record):
        if "resources" not in record:
            return record
        resources = {mode: [resource_name(name) for name in names] for mode, names in record["resources"].items()}
        return dict(record, resources=resources)

    visible = dict(with_relative_resources(context), workspace=".")
    if "previous_results" in context:
        visible.update(prompt_history(context))
    if "recalled" in context:
        visible["recalled"] = {ref: with_relative_resources(record) for ref, record in context["recalled"].items()}
    return visible


class CLIBackend:
    def __init__(self, executable, driver_fd=None):
        self.driver_fd = driver_fd
        self.executable = os.path.abspath(executable)
        self.children = set()
        self.guard = threading.Lock()
        self.stopping = False

    def cancel(self):
        with self.guard:
            self.stopping = True
            pending = [process for process in self.children if process.poll() is None]
            for process in pending:
                signal_group(process, signal.SIGTERM)
        deadline = time.monotonic() + 2
        for process in pending:
            try:
                process.wait(timeout=max(0, deadline - time.monotonic()))
            except subprocess.TimeoutExpired:
                signal_group(process, signal.SIGKILL)

    def turn(self, role, thread, context, notify):
        schema = LEAD if role == "lead" else WORKER
        guide = LEAD_SKILL.read_text(encoding="utf-8") + "\n" + LEAD_FORMAT if role == "lead" else WORKER_ROLE
        if "earlier_goals" in context:
            guide += "\nThe last goal is current. earlier_goals contains the original brief and relevant older goals. Ask for missing context via needs_input."
        if "available_evidence" in context:
            schema = WORKER_WITH_READS
            guide += ("\navailable_evidence lists input IDs and counts of omitted evidence strings. Before acting on those "
                      "details, request all needed IDs together with outcome=read_inputs, references=[\"T1\"], "
                      "a short summary, empty peer, and empty evidence, checks and notices. The next turn contains "
                      "the requested evidence. For other outcomes use references=[].")
        if role == "lead" and "worker_backends" in context:
            guide += "\nThe operator chose the names and providers in worker_backends. Use those exact names when assigning work."
        guide += "\nUse workspace-relative file references in findings and handoffs. Include machine-specific paths or host details only when the operator asks for them."
        payload = json.dumps(_prompt_context(context), ensure_ascii=False)
        prompt = f"orchestra role={role}\n{guide}\n\nTurn context (JSON)\n{payload}"
        with tempfile.TemporaryDirectory(prefix="orchestra-schema-") as temp, tempfile.TemporaryFile() as errors:
            path = Path(temp) / "reply.json"
            path.write_text(json.dumps(schema), encoding="utf-8")
            cmd = self._command(thread, context, path)
            if self.driver_fd is not None:
                cmd = [sys.executable, "-I", "-B", str(Path(__file__).with_name("lease_exec.py")), *cmd]
            with self.guard:
                if self.stopping:
                    raise WorkflowError("This turn was cancelled")
                process = subprocess.Popen(cmd, cwd=context["workspace"], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                           stderr=errors, text=True, encoding="utf-8", start_new_session=True,
                                           pass_fds=() if self.driver_fd is None else (self.driver_fd,))
                self.children.add(process)
            measurement = dict(prompt_bytes=len(prompt.encode("utf-8")), resumed=bool(thread), tokens=None)

            def observe(kind, value):
                if kind == "tokens":
                    measurement["tokens"] = value
                else:
                    notify(kind, value)

            try:
                return self._read(process, prompt, thread, observe, errors)
            finally:
                if process.poll() is None:
                    signal_group(process, signal.SIGTERM)
                    try:
                        process.wait(timeout=3)
                    except subprocess.TimeoutExpired:
                        signal_group(process, signal.SIGKILL)
                        process.wait()
                if not process.stdin.closed:
                    try:
                        process.stdin.close()
                    except BrokenPipeError:
                        pass
                process.stdout.close()
                with self.guard:
                    self.children.discard(process)
                notify("usage", measurement)


class Codex(CLIBackend):
    def __init__(self, driver_fd=None):
        super().__init__(codex_bin(), driver_fd)

    def _command(self, thread, context, path):
        cmd = [self.executable, "exec"]
        if thread:
            cmd.append("resume")
        cmd += ["--json", "--skip-git-repo-check", "--output-schema", str(path)]
        if context.get("team_size") == 0:
            cmd.extend(["-c", "features.multi_agent=false", "-c", "features.multi_agent_v2=false"])
        if context.get("sandbox"):
            cmd.extend(["-c", "sandbox_mode=" + json.dumps(context["sandbox"])])
        if thread:
            cmd.append(thread)
        cmd.append("-")
        return cmd

    @staticmethod
    def _read(process, prompt, thread, notify, errors):
        try:
            process.stdin.write(prompt)
            process.stdin.close()
        except BrokenPipeError:
            pass
        final, problem, completed = "", "", False
        for line in process.stdout:
            if not line.strip():
                continue
            event = json.loads(line)
            kind = event.get("type")
            item = event.get("item") or {}
            if kind == "thread.started":
                reported = event.get("thread_id")
                if not isinstance(reported, str) or not reported.strip():
                    raise WorkflowError("Codex returned an invalid thread ID")
                if thread and thread != reported:
                    raise WorkflowError("Codex resumed a different thread. Handoff stopped.")
                thread = reported
                notify("thread", reported)
            elif kind == "turn.started":
                final, problem, completed = "", "", False
            elif kind == "item.completed" and item.get("type") == "agent_message":
                final = item["text"]
            elif kind == "item.completed" and item.get("type") in ("collab_tool_call", "collab_agent_tool_call"):
                notify("subagent", {k: item[k] for k in ("tool", "receiver_thread_ids", "status") if k in item})
            elif kind in ("item.started", "item.completed") and item.get("type") == "command_execution":
                command = str(item.get("command", ""))[:1200]
                if kind == "item.started":
                    notify("activity", "Command  " + command)
                else:
                    output = str(item.get("aggregated_output") or "")
                    command_activity(notify, f"Exit {item.get('exit_code')}  {command}", output)
            elif kind == "item.completed" and item.get("type") == "file_change":
                notify("activity", "File changes  " + json.dumps(item.get("changes", []), ensure_ascii=False)[:4000])
            elif kind == "turn.completed":
                completed = True
                if thread:
                    notify("tokens", event.get("usage"))
            elif kind == "turn.failed":
                error = event.get("error") or {}
                detail = error.get("message") if isinstance(error, dict) else str(error)
                raise WorkflowError(detail or event.get("message") or "Codex reported a failed turn")
            elif kind == "error":
                error = event.get("error") or {}
                problem = event.get("message") or (error.get("message", "") if isinstance(error, dict) else str(error))
        code = process.wait()
        if code or not (thread and completed and final):
            errors.seek(0, os.SEEK_END)
            errors.seek(max(0, errors.tell() - 1600))
            detail = problem or errors.read().decode("utf-8", errors="replace").strip() or "Incomplete Codex turn"
            raise WorkflowError(f"Codex did not complete the turn (exit {code}): {detail}")
        try:
            return json.loads(final)
        except json.JSONDecodeError as exc:
            raise WorkflowError("The final Codex response is not valid JSON") from exc
