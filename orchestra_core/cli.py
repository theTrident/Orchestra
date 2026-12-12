import argparse
import json
import os
import sys
from pathlib import Path
from textwrap import shorten

from .demo import GOAL, seating_goal
from .engine import Runner, prompt_key
from .store import StaleDraft, Store, WorkflowError
from .terminal import Terminal
from .usage import usage_report, usage_text
from .version import checkout_version
from .watch import evidence_view, inspect_worker, inspection, question_lines, status_attention, task_logs, task_status

PHASE = {"lead": "Lead working", "workers": "Workers running", "waiting": "Awaiting your decision", "done": "Completed"}


def backend_name(value):
    if value in ("agy", "antigravity", "gemini"):
        return "agy"
    if value == "codex":
        return value
    raise argparse.ArgumentTypeError("Choose codex or agy (Google Antigravity CLI)")


def worker_binding(value):
    name, separator, provider = value.partition("=")
    if not (name and separator and provider):
        raise argparse.ArgumentTypeError("Use --worker NAME=BACKEND, for example --worker reviewer=agy")
    return name, backend_name(provider)


def worker_count(value):
    try:
        number = int(value)
        if number > 0:
            return number
    except ValueError:
        pass
    raise argparse.ArgumentTypeError("Choose a positive number of workers")


def team_options(command, dest):
    group = command.add_mutually_exclusive_group()
    group.add_argument("--workers", type=worker_count, dest=dest, metavar="N", help="Use this many named workers")
    group.add_argument("--solo", dest=dest, action="store_const", const=0, help="Use only the lead session")
    group.add_argument("--worker", dest=dest + "_bindings", action="append", type=worker_binding,
                       metavar="NAME=BACKEND", help="Set one named worker's provider. Repeat for each worker on the team.")


def parser():
    p = argparse.ArgumentParser(prog="orchestra", description="Run orchestra in your project and describe a task to the lead.")
    p.add_argument("--version", action="store_true", help="Show the version of this Orchestra checkout")
    team_options(p, "prompt_workers")
    sub = p.add_subparsers(dest="cmd")
    start = sub.add_parser("start", help="Start a workflow with real provider sessions")
    for command, dest in ((p, "prompt_backend"), (start, "backend")):
        command.add_argument("--backend", type=backend_name, dest=dest, metavar="{codex,agy}",
                             help="Provider for the lead and for workers without an explicit roster (default: codex)")
    start.add_argument("goal", help="Task for the lead session")
    team_options(start, "workers")
    start.add_argument("--workspace", default=".", help="Working directory shared by the sessions")
    start.add_argument("--keep-command-logs", action="store_true", help="Save long worker command output for inspection with orchestra logs")
    start.add_argument("--sandbox", choices=["read-only", "workspace-write"], help="Codex sandbox level (agy uses its own terminal sandbox)")
    demo = sub.add_parser("demo", help="Try the offline demo or a live engineering exercise")
    demo.add_argument("case", nargs="?", choices=("dma", "telemetry"), help="Engineering exercise using a signed-in Codex")
    cont = sub.add_parser("resume", help="Continue a run or return to its open question")
    cont.add_argument("run", nargs="?", help="Run ID (defaults to this workspace)")
    cont.add_argument("--retry", action="store_true", help="Retry a failed or interrupted turn")
    answer = sub.add_parser("answer", help="Answer an open question and continue the run")
    answer.add_argument("run")
    answer.add_argument("question", help="Question ID, for example Q1")
    answer.add_argument("text")
    memory = answer.add_mutually_exclusive_group()
    memory.add_argument("--remember", metavar="RULE", help="Save a preference for this workspace and backend")
    memory.add_argument("--remember-project", metavar="RULE", help="Save a preference for every backend in this workspace")
    more = sub.add_parser("followup", help="Give a follow-up task to the same lead session")
    more.add_argument("run")
    more.add_argument("text")
    for command in (start, demo, cont, answer, more):
        group = command.add_mutually_exclusive_group()
        group.add_argument("--interactive", dest="interactive", action="store_true", help="Wait for decisions and follow-up tasks in this terminal")
        batch_help = ("Pause the offline demo at a question or use simulated decisions in an engineering exercise"
                      if command is demo else "Return to the shell when the run needs input or finishes")
        group.add_argument("--batch", dest="interactive", action="store_false", help=batch_help)
        command.set_defaults(interactive=None)
    status = sub.add_parser("status", help="Show sessions, deliveries, and open questions")
    status.add_argument("run", nargs="?", help="Run ID (defaults to this workspace)")
    status.add_argument("--json", action="store_true", help="Print the full state and event history as JSON")
    usage = sub.add_parser("usage", help="Show recorded provider token counts and prompt sizes")
    usage.add_argument("run", nargs="?", help="Run ID (defaults to this workspace)")
    usage.add_argument("--json", action="store_true", help="Print session and team counts as JSON")
    handoff = sub.add_parser("report", help="Print a Markdown handoff from the saved run")
    handoff.add_argument("run", nargs="?", help="Run ID (defaults to this workspace)")
    evidence = sub.add_parser("evidence", help="Read saved deliveries, assignment conclusions or questions")
    evidence.add_argument("references", nargs="+", metavar="REF", help="Saved record IDs such as T1, A1 or Q1")
    evidence.add_argument("--run", help="Run ID (defaults to this workspace)")
    evidence.add_argument("--check", action="store_true", help="Compare delivery inputs and required checks with the current workspace")
    worker = sub.add_parser("worker", help="Inspect one worker by name or task ID")
    worker.add_argument("name")
    worker.add_argument("--run", help="Run ID (defaults to this workspace)")
    worker.add_argument("--watch", action="store_true", help="Follow reported activity and deliveries")
    logs = sub.add_parser("logs", help="List or read saved long command output for a task")
    logs.add_argument("task", metavar="TASK", help="Task ID such as T1")
    logs.add_argument("log_id", nargs="?", metavar="LOG_ID", help="Log ID printed in the task's list")
    logs.add_argument("--run", help="Run ID (defaults to this workspace)")
    sub.add_parser("list", help="List saved runs")
    return p


def progress(state):
    if state.get("acceptance_status") == "incomplete" and state["phase"] == "done":
        return "Closed with outstanding checks"
    return "Turn failed (retry available)" if state["error"] else PHASE[state["phase"]]


def resume_command(state):
    if state["workspace"] == str(Path.cwd()):
        return "orchestra resume"
    return f"orchestra resume {state['id']}"


def show(state, interactive=False, *, status=False):
    if not interactive:
        print(f"Run {state['id']} | {state['backend']} | {progress(state)}", flush=True)
        if status:
            attention = status_attention(state)
            if attention:
                print("Needs attention", *attention, sep="\n")
        print(f"Workspace   {state['workspace']}")
        if state.get("worker_backends"):
            print("Workers     " + ", ".join(f"{name}={provider}" for name, provider in state["worker_backends"].items()))
    print(f"Task {len(state['goals'])}      {shorten(state['goals'][-1], width=140)}")
    if not interactive:
        print(f"Lead session     {state['lead']['thread'] or 'pending'}")
        for name, actor in state["workers"].items():
            print(f"Worker session   {name}  {actor['thread'] or 'pending'}")
        for task in state["tasks"]:
            result = task.get("result") or {}
            sources = " <- " + ", ".join(task["inputs"]) if task["inputs"] else ""
            print(f"  {task['id']} [{task_status(state, task, elapsed=True)}] {task['worker']}{sources}  {result.get('summary') or task['instruction']}")
    if state["error"]:
        print(f"Last error   {state['error']}")
    if state["phase"] == "waiting":
        if not status:
            print("", *question_lines(state["questions"][-1]), sep="\n")
        if not interactive:
            print(f"To answer, run {resume_command(state)}.")
    if state["phase"] == "done":
        print("\nLead conclusion\n" + state["result"])
    sys.stdout.flush()


def read_line(label, draft=""):
    if draft:
        import readline
        readline.set_startup_hook(lambda: readline.insert_text(draft))
    try:
        return input(label).strip()
    except EOFError:
        return "/quit"
    finally:
        if draft:
            readline.set_startup_hook()


def last_update(state):
    return state.get("updated") or state["created"]


def run_summaries(store):
    return store.runs(summaries=True, on_error=lambda exc: print(exc, file=sys.stderr))


def workspace_runs(store, include_history, provider=None):
    here = str(Path.cwd())
    runs = [s for s in run_summaries(store)
            if s["workspace"] == here and (provider is None or s["backend"] == provider)]
    runs.sort(key=lambda s: (s["phase"] != "done", last_update(s)), reverse=True)
    if include_history:
        return runs
    unfinished = [s for s in runs if s["phase"] != "done"]
    if unfinished or not runs:
        return unfinished
    # Snapshots can share a timestamp. Let the caller choose if the latest times tie.
    latest = last_update(runs[0])
    return [s for s in runs if last_update(s) == latest]


def select_run(store, args, interactive, terminal=None, provider=None):
    if args.run:
        if provider and store.read(args.run)["backend"] != provider:
            raise WorkflowError("The requested backend differs from this saved team. Resume without --backend to use its provider.")
        return args.run
    runs = workspace_runs(store, include_history=args.cmd == "resume" and interactive, provider=provider)
    human_status = args.cmd == "status" and not args.json
    if not runs:
        message = f"No {provider} runs in this workspace." if provider else "No runs in this workspace. Start a task with orchestra."
        if human_status:
            print(message)
            return None
        raise WorkflowError(message)
    if len(runs) == 1:
        return runs[0]["id"]
    choices = {str(i): state for i, state in enumerate(runs, 1)}
    rows = "\n".join(f"  {number}. {s['id']}  {s['backend']}  {last_update(s)}  {progress(s)}  {shorten(s['goals'][-1], width=88)}"
                     for number, s in choices.items())
    if human_status:
        if terminal:
            terminal.teams("Teams in this workspace", runs, progress)
            terminal.prose("Use orchestra resume to choose a team.")
        else:
            print(f"Matching runs in this workspace\n{rows}\nUse orchestra resume to choose a run.")
        return None
    if args.cmd != "resume" or not interactive:
        if args.cmd in ("worker", "evidence", "logs"):
            selector = {"worker": "NAME", "evidence": "REF", "logs": "TASK"}[args.cmd]
            raise WorkflowError(f"Choose a run with orchestra {args.cmd} {selector} --run RUN_ID.\n{rows}")
        raise WorkflowError(f"Multiple runs match. Use orchestra {args.cmd} RUN_ID.\n{rows}")
    if terminal:
        terminal.teams("Choose a team", runs, progress, numbered=True)
        terminal.prose("Enter for team 1   /quit to leave")
        prompt = terminal.prompt("Team number")
    else:
        print(f"Choose a team in this workspace\n{rows}")
        prompt = "Team number (Enter for 1, /quit to leave)> "
    while True:
        choice = read_line(prompt) or "1"
        if choice == "/quit":
            return None
        if choice in choices:
            return choices[choice]["id"]
        print(f"Enter a number from 1 to {len(runs)}.")


def next_prompt(state, terminal):
    if terminal:
        return terminal.next_prompt(state)
    show(state, interactive=True)
    if state["phase"] == "waiting":
        if state["questions"][-1]["options"]:
            return "Your decision (number or text, /quit to leave)> "
        return "Your decision (/quit to leave)> "
    if state["backend"] == "demo":
        return "Guests for the next exhibition with this team (/quit to leave)> "
    return "Next task for this team (/quit to leave)> "


def interact(drive, store, state, terminal):
    prompt = next_prompt(state, terminal)
    while True:
        waiting = state["phase"] == "waiting"
        draft = terminal.draft if terminal else ""
        if draft:
            terminal.draft = ""
            print("Your unsent draft is ready to edit.")
        text = read_line(prompt, draft)
        if text == "/quit":
            print(f"Saved. Continue with {resume_command(state)}.")
            return
        if not text:
            continue
        command, _, arg = text.partition(" ")
        try:
            message = inspection(store, state["id"], text, active=False, inline=terminal.observe_worker if terminal else None)
        except (OSError, WorkflowError) as exc:
            message = str(exc)
        if message is not None:
            if message:
                print(message)
            elif command == "/worker":
                snapshot = store.read(state["id"])
                if snapshot["phase"] in ("waiting", "done"):
                    state = snapshot
                    prompt = next_prompt(state, terminal)
            continue
        if command in ("/next", "/lead", "/after"):
            try:
                state = drive(command=text, expected_prompt=prompt_key(state))
            except WorkflowError as exc:
                snapshot = store.read(state["id"])
                if snapshot.get("error") or snapshot["phase"] in ("workers", "lead"):
                    raise
                print(exc)
                if isinstance(exc, StaleDraft):
                    state = snapshot
                    prompt = next_prompt(state, terminal)
                    if terminal:
                        terminal.draft = text
                continue
            prompt = next_prompt(state, terminal)
            continue
        if waiting:
            q = state["questions"][-1]
            rule = None
            if command in ("/remember", "/remember-project"):
                text = rule = arg.strip()
                if not rule:
                    print(f"Use {command} RULE to answer and save a preference.")
                    continue
            try:
                state = drive(answer=(q["id"], text), remember=rule if command == "/remember" else None,
                              remember_project=rule if command == "/remember-project" else None)
            except WorkflowError as exc:
                if not state.get("rework_hold"):
                    raise
                snapshot = store.read(state["id"])
                if snapshot["phase"] != "waiting":
                    raise
                print(exc)
                if prompt_key(snapshot) != prompt_key(state):
                    state = snapshot
                    prompt = next_prompt(state, terminal)
                continue
        else:
            if state["backend"] == "demo":
                text = seating_goal(text)
                if text is None:
                    print("Enter a guest count from 1 to 999999 or /quit.")
                    continue
            state = drive(followup=text, expected_goal_count=len(state["goals"]))
        prompt = next_prompt(state, terminal)


def report(event):
    print(f"  [{event['kind']}] {event['text']}", flush=True)


def report_interactive(event):
    kind = event["kind"]
    if kind == "work":
        sources = " using results from " + ", ".join(event["inputs"]) if event["inputs"] else ""
        line = f"{event['actor']} is working on {event['task']}{sources}."
    elif kind == "delivered":
        line = f"{event['actor']} sent {event['task']} to the lead."
    elif kind == "delegate":
        line = shorten(event["text"], width=100)
    elif kind in {"lead", "subagent", "retry", "error", "permission"}:
        line = event["text"]
    else:
        return
    print(f"  {line}", flush=True)


def main(argv=None):
    p = parser()
    args = p.parse_args(argv)
    if args.version:
        print(checkout_version())
        return 0
    requested = args.prompt_workers
    provider = args.prompt_backend
    run_id = None
    terminal = Terminal.current()
    prompted = args.cmd is None
    try:
        worker_backends = {}
        for name, backend in (args.prompt_workers_bindings or []) + (getattr(args, "workers_bindings", None) or []):
            if name in worker_backends:
                raise WorkflowError(f"Worker {name} is listed more than once. Specify one provider per worker.")
            worker_backends[name] = backend
        start_backend = getattr(args, "backend", None)
        if start_backend and provider and start_backend != provider:
            raise WorkflowError("Choose a single backend for this run.")
        provider = start_backend or provider
        if prompted:
            if terminal:
                terminal.welcome()
                prompt = terminal.prompt("Task for the lead")
            else:
                prompt = "Task for the lead (/demo, /resume, /backend agy, /solo, /quit)> "
            text = read_line(prompt)
            while text:
                selection, _, remainder = text.partition(" ")
                if selection not in ("/solo", "/workers", "/backend"):
                    break
                if selection == "/backend":
                    name, _, remainder = remainder.strip().partition(" ")
                    try:
                        provider = backend_name(name)
                    except argparse.ArgumentTypeError as exc:
                        print(exc)
                        text = read_line(prompt)
                        continue
                    else:
                        print(f"Backend set to {provider}.")
                elif selection == "/solo":
                    requested = 0
                    print("Using the lead session only.")
                else:
                    parts = remainder.split(maxsplit=1)
                    try:
                        requested = worker_count(parts[0] if parts else "")
                        print(f"Team size set to {requested}.")
                    except argparse.ArgumentTypeError as exc:
                        print(exc)
                        text = read_line(prompt)
                        continue
                    remainder = parts[1] if len(parts) > 1 else ""
                text = remainder.strip() or read_line(prompt)
            if not text or text == "/quit":
                return 0
            command = [text[1:], "--interactive"] if text in {"/demo", "/resume"} else ["start", "--interactive", "--", text]
            args = p.parse_args(command)
        if provider and args.cmd not in ("start", "resume"):
            raise WorkflowError("Use --backend to start a team or select one to resume.")
        if worker_backends and args.cmd != "start":
            raise WorkflowError("Use --worker when starting a team. Existing teams keep their saved roster.")
        interactive = getattr(args, "interactive", None)
        if interactive is None:
            interactive = sys.stdin.isatty()
        if not interactive:
            terminal = None
        if args.cmd == "demo" and args.case:
            script = Path(__file__).resolve().parents[1] / "tests/engineering_cases.py"
            command = [sys.executable, "-B", str(script), args.case]
            if interactive:
                command.append("--interactive")
            os.execv(sys.executable, command)
        store = Store()
        if args.cmd == "list":
            runs = run_summaries(store)
            if terminal:
                terminal.teams("Saved teams", runs, progress)
            else:
                for state in runs:
                    print(f"{state['id']}  {progress(state)}  {state['backend']}  {state['goals'][-1]}")
            return 0
        if args.cmd in {"resume", "status", "usage", "worker", "report", "evidence", "logs"}:
            run_id = select_run(store, args, interactive, terminal, provider)
            if run_id is None:
                return 0
        if args.cmd == "usage":
            state = store.read(run_id)
            print(json.dumps(usage_report(state), indent=2) if args.json else usage_text(state))
            return 0
        if args.cmd == "evidence":
            print(evidence_view(store.read(run_id), args.references, args.check))
            return 0
        if args.cmd == "logs":
            print(task_logs(store, run_id, args.task, args.log_id))
            return 0
        if args.cmd == "report":
            from .handoff import handoff_report
            print(handoff_report(store.read(run_id)))
            return 0
        if args.cmd == "worker":
            inspect_worker(store, run_id, args.name, args.watch)
            return 0
        if args.cmd == "status":
            state = store.read(run_id)
            if args.json:
                print(json.dumps(state, ensure_ascii=False, indent=2))
            elif terminal:
                terminal.status(state, progress(state), resume_command(state))
            else:
                show(state, status=True)
            return 0
        if args.cmd in ("start", "demo"):
            demo = args.cmd == "demo"
            size = getattr(args, "workers", None)
            if size is not None and requested is not None and size != requested:
                raise WorkflowError("Choose a single team size or solo mode for this run.")
            if size is None:
                size = requested
            if worker_backends and size is not None:
                raise WorkflowError("Choose either a named --worker roster, --workers N or --solo.")
            run_id = store.create(GOAL if demo else args.goal, "." if demo else args.workspace,
                                  "demo" if demo else provider or "codex", None if demo else args.sandbox,
                                  None if demo else size, worker_backends=worker_backends,
                                  keep_command_logs=not demo and args.keep_command_logs)
        elif args.cmd in {"answer", "followup"}:
            run_id = args.run
        if args.cmd in ("resume", "answer", "followup") and requested is not None:
            if store.read(run_id).get("team_size") != requested:
                raise WorkflowError("The requested worker count conflicts with the saved team size. "
                                    "Omit --solo and --workers to use the saved team.")
        if terminal:
            terminal.session(store.read(run_id), prompted, show_task=args.cmd != "followup")
            reporter = terminal.report
        else:
            print(f"Run ID  {run_id}", flush=True)
            if interactive:
                print("Progress appears here automatically. Reply when prompted.", flush=True)
            reporter = report_interactive if interactive else report
        runner = Runner(store, reporter)

        def drive(**options):
            return runner.drive(run_id, interaction=terminal.working if terminal else None, **options)

        if args.cmd == "answer":
            state = drive(answer=(args.question, args.text), remember=args.remember, remember_project=args.remember_project)
        elif args.cmd == "followup":
            state = drive(followup=args.text)
        else:
            state = drive(retry=getattr(args, "retry", False))
        if interactive:
            interact(drive, store, state, terminal)
        else:
            show(state)
        return 0
    except (WorkflowError, OSError, ValueError) as exc:
        print(f"orchestra: {exc}", file=sys.stderr)
        if run_id and args.cmd != "status":
            print(f"Inspect the run with orchestra status {run_id}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("\nStopped. The run state has been saved.", file=sys.stderr)
        return 130
