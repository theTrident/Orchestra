"""Google Antigravity CLI adapter for structured, resumable actor turns."""
import json
import os
import shutil

from .backend import CLIBackend
from .store import WorkflowError


def agy_bin():
    name = os.environ.get("ORCHESTRA_AGY_BIN") or os.environ.get("TT_AGY_BIN") or "agy"
    executable = shutil.which(name)
    if executable is None:
        raise WorkflowError(f"Antigravity CLI executable was not found: {name}. Install agy or set ORCHESTRA_AGY_BIN.")
    return executable


def validate_agy_options(sandbox, team_size):
    if sandbox:
        raise WorkflowError("Antigravity cannot enforce the requested Codex sandbox level. "
                            "Omit --sandbox to use Antigravity's native terminal sandbox, or use --backend codex.")
    if team_size == 0:
        raise WorkflowError("Antigravity has no session option to disable all native subagents. "
                            "Use --backend codex --solo for strict solo execution, or omit --solo for Antigravity.")


def _fields(value):
    return value if isinstance(value, dict) else {}


def report_step(step, notify):
    state = step.get("state")
    if state not in ("ACTIVE", "DONE", "ERROR"):
        return
    agents = _fields(step.get("subagent_info")).get("subagents")
    receivers = []
    if isinstance(agents, list):
        for agent in agents:
            identifier = _fields(agent).get("conversation_id")
            if isinstance(identifier, str) and identifier:
                receivers.append(identifier)
    if receivers:
        notify("subagent", {
            "tool": step["tool_name"] if isinstance(step.get("tool_name"), str) else "invoke_subagent",
            "receiver_thread_ids": receivers,
            "status": state.lower(),
        })
    tool = _fields(step.get("tool_info"))
    name = tool.get("name") or step.get("tool_name")
    if not isinstance(name, str) or not name:
        return
    parameters = _fields(tool.get("parameters"))
    subject = parameters.get("CommandLine") or parameters.get("TargetFile") or parameters.get("Path") or ""
    description = f"{name}  {str(subject)[:1200]}".rstrip()
    output = tool.get("output") or _fields(tool.get("error")).get("message")
    if state != "ACTIVE" and output:
        description += "\n" + str(output)[-4000:]
    notify("activity", f"{state.title()}  {description}")


class Antigravity(CLIBackend):
    def __init__(self, driver_fd=None):
        super().__init__(agy_bin(), driver_fd)

    def _command(self, thread, context, schema_path):
        validate_agy_options(context.get("sandbox"), context.get("team_size"))
        command = [self.executable, "--input-format", "stream-json", "--output-format", "stream-json",
                   "--json-schema", str(schema_path), "--sandbox", "--disable-slash-commands"]
        if thread:
            command.extend(["--conversation", thread])
        return command

    @staticmethod
    def _read(process, prompt, thread, notify, errors):
        message = {"event": "user", "message": {"content": prompt}}
        try:
            process.stdin.write(json.dumps(message, ensure_ascii=False) + "\n")
            process.stdin.close()
        except BrokenPipeError:
            pass
        conversation = None
        reply = None
        for line in process.stdout:
            if not line.strip():
                continue
            try:
                event = json.loads(line)
            except json.JSONDecodeError as exc:
                raise WorkflowError("Antigravity returned an invalid JSON event") from exc
            if not isinstance(event, dict) or not isinstance(event.get("event"), str):
                raise WorkflowError("Antigravity returned a malformed event")
            kind = event["event"]
            if reply is not None:
                raise WorkflowError("Antigravity returned an event after the final result")
            if kind == "init":
                reported = event.get("conversation_id")
                if conversation or not isinstance(reported, str) or not reported.strip():
                    raise WorkflowError("Antigravity returned an invalid conversation ID")
                if thread and thread != reported:
                    raise WorkflowError("Antigravity resumed a different conversation. Handoff stopped.")
                conversation = reported
                notify("thread", reported)
            elif kind == "step_update":
                step = event.get("step_update")
                if not conversation or not isinstance(step, dict) or step.get("conversation_id") != conversation:
                    raise WorkflowError("Antigravity reported activity for an unexpected conversation")
                report_step(step, notify)
            elif kind == "result":
                result = event.get("result")
                if not isinstance(result, dict):
                    raise WorkflowError("Antigravity returned a malformed result")
                if result.get("status") != "SUCCESS":
                    raise WorkflowError(f"Antigravity turn failed ({result.get('status')}): "
                                        f"{result.get('error') or 'No further details'}")
                if not conversation or result.get("conversation_id") != conversation:
                    raise WorkflowError("Antigravity returned a result for an unexpected conversation")
                reply = result.get("structured_output")
                if not isinstance(reply, dict):
                    raise WorkflowError("Antigravity did not return structured JSON output")
        code = process.wait()
        errors.seek(0, os.SEEK_END)
        errors.seek(max(0, errors.tell() - 16384))
        diagnostics = errors.read().decode("utf-8", errors="replace")
        if code or reply is None:
            detail = diagnostics[-1600:].strip() or "Incomplete event stream"
            raise WorkflowError(f"Antigravity did not complete the turn (exit {code}): {detail}")
        if any("headless mode cannot prompt for" in line and "auto-denied" in line
               for line in diagnostics.splitlines()):
            notify("permission", "Antigravity could not request approval in headless mode. "
                                 "One or more tool actions were denied.")
        return reply
