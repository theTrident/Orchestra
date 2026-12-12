"""Persistent orchestration of one lead and a team of reusable worker threads."""
import threading
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from pathlib import Path

from .antigravity import Antigravity
from .backend import COMMAND_PREVIEW, Codex
from .command_logs import recover_logs, save_output
from .coordination import commit_jobs, delivery_input, find_task, peer_target, plan_notices, restore_recheck_inputs
from .demo import Demo, seating_goal, seating_guests
from .evidence import current_source, describe_issues, record_checks, replacements, review_issues, snapshot
from .history import decisions, defer_evidence, lead_history, recall, worker_history
from .protocol import validate_lead, validate_worker
from .resources import resource_conflict
from .rework import rework_reason
from .store import StaleDraft, WorkflowError, now
from .usage import interrupt_usage, record_usage


MAX_AUTOMATIC_WORKER_TURNS = 3
WORKER_RETRY_GUIDANCE = (
    "Your previous turn has no confirmed reply. Use the saved inputs and checkpoint for this task. "
    "Before repeating a change, inspect the affected files and outputs. In a Git workspace, check "
    "the worktree, staged changes, and committed contents. For an external action, check its outcome "
    "within the original permissions. If the intended change is already present, verify it and report "
    "the result. If you cannot safely determine whether to repeat an action, return needs_input."
)


class _DriverFailure(WorkflowError):
    """The driver must reopen the last saved snapshot before continuing."""


def prompt_key(state):
    question = state["questions"][-1]["id"] if state["phase"] == "waiting" else None
    return len(state["goals"]), state["phase"], question


def _dispatch_wait(worker, claims, busy, limit, workspace):
    """Explain the same reservations and capacity limits used for dispatch."""
    if None in busy:
        return "waiting for the lead to review an update"
    if worker in busy:
        return f"waiting for {worker} to finish {busy[worker][0]}"
    for owner, (item_id, held) in busy.items():
        conflict = resource_conflict(claims, held)
        if conflict:
            path = Path(conflict[3])
            display = path.relative_to(workspace) if path.is_relative_to(workspace) else path
            return f"waiting for {item_id} ({owner}) to release {display}"
    if len(busy) >= limit:
        return "waiting for an available worker slot"
    return None


class Runner:
    def __init__(self, store, report=None, backend=None):
        self.store = store
        self.report = report or (lambda event: None)
        self.injected_backend = backend
        self.guard = threading.RLock()
        self.wakeup = threading.Event()

    def event(self, kind, text, **details):
        # State transitions and their receipts share a snapshot and the driver lock.
        item = dict(at=now(), kind=kind, text=text, **details)
        self.state["events"].append(item)
        self._save(item)

    def _save(self, event=None):
        # After a failed write or report, a later worker must not save this driver's in-memory state.
        if self.driver_failure is not None:
            raise self.driver_failure
        try:
            self.store.save(self.state)
            if event is not None:
                self.report(event)
        except Exception as exc:
            self.driver_failure = _DriverFailure(f"Driver stopped for run {self.state['id']}: {exc}")
            self.wakeup.set()
            raise self.driver_failure from exc

    def _goal_text(self, text):
        text = text.strip()
        if not text:
            raise WorkflowError("Enter a nonempty task")
        if self.injected_backend is None and self.state["backend"] == "demo":
            text = seating_goal(text) or text
            if seating_guests(text) is None:
                raise WorkflowError("The offline demo accepts a guest count from 1 to 999999 for the next exhibition.")
        return text

    def _start_goal(self, text):
        self.state["goals"].append(text)
        self.state.pop("acceptance_status", None)
        self.state.update(phase="lead", result=None)
        self.event("followup", text)

    def submit(self, text, expected_assignment=None):
        """Handle an operator line while this driver owns the run."""
        with self.guard:
            state = self.state
            command, _, arg = text.strip().partition(" ")
            arg = arg.strip()
            if (expected_assignment is not None and (command in ("/lead", "/after") or not command.startswith("/"))
                    and (expected_assignment != len(state["goals"]) or state["phase"] == "done")):
                raise StaleDraft(f"Task {expected_assignment} has finished. Your draft is ready to edit for the next task.")
            if state.get("rework_hold") and command != "/next":
                raise WorkflowError("Answer the rework decision first. Choose 1 to stop or 2 to continue once.")
            if command == "/after":
                if state["phase"] == "done":
                    raise WorkflowError("Start the next task before adding a dependency")
                args = arg.split()
                if len(args) != 2:
                    raise WorkflowError("Use /after WORKER SOURCE, with worker names or task IDs")
                target, source = (find_task(state, token, current=True) for token in args)
                if not target or not source or target is source:
                    raise WorkflowError("Choose two distinct assigned workers from /workers")
                latest = find_task(state, "@" + target["worker"], current=True)
                if latest is not target:
                    raise WorkflowError(f"Use {latest['id']} for the current work of {target['worker']}")
                if source["id"] in target["inputs"]:
                    return "This dependency is already recorded."
                change = dict(worker=target["worker"], instruction=f"Verify the delivery using {source['id']}.", inputs=[source["id"]])
                message = f"{target['worker']} requires {source['id']}"
                action = dict(action="adjust", jobs=[change], message=message, options=[], recommendation="")
                planned = validate_lead(action, state, live=True)
                commit_jobs(state, planned)
                if state["phase"] == "waiting":
                    state["questions"][-1]["superseded"] = True
                state["phase"] = "workers"
                self.event("adjusted", message, affected=list(planned), operator=True)
            elif command == "/next" or (state["phase"] == "done" and (command == "/lead" or not command.startswith("/"))):
                goal = self._goal_text(arg if command.startswith("/") else text)
                state.setdefault("queued_tasks", []).append(goal)
                self.event("queued", goal)
            else:
                if command.startswith("/") and command != "/lead":
                    raise WorkflowError("Unknown workflow command. Use /help.")
                note = arg if command == "/lead" else text.strip()
                if not note:
                    raise WorkflowError("Enter a message for the lead")
                messages = state.setdefault("operator_messages", [])
                item = dict(id=f"M{len(messages)+1}", assignment=len(state["goals"]), text=note, reviewed=False)
                messages.append(item)
                if state["phase"] == "waiting":
                    state["questions"][-1]["superseded"] = True
                    state["phase"] = "lead"
                self.event("operator", note, message_id=item["id"])
            self.wakeup.set()
            return ""

    def drive(self, run_id, *, answer=None, remember=None, followup=None, expected_goal_count=None, retry=False,
              command=None, expected_prompt=None, interaction=None, remember_project=None):
        with self.store.lock(run_id) as driver_lock:
            self.driver_failure = None
            self.state = state = self.store.read(run_id)
            if expected_prompt is not None and expected_prompt != prompt_key(state):
                raise StaleDraft("Another terminal advanced this run. Check the current prompt and try again.")
            if state.get("keep_command_logs"):
                recover_logs(self.store.directory(run_id))
            if answer is not None:
                self._answer(*answer, remember=remember, remember_project=remember_project)
                if state["phase"] == "done":
                    return state
            if followup is not None:
                if expected_goal_count is not None and len(state["goals"]) != expected_goal_count:
                    raise WorkflowError("Another terminal has already started the next task. Use orchestra resume to see it.")
                if state["phase"] != "done" or state.get("queued_tasks"):
                    raise WorkflowError("Resume the team before giving it another follow-up.")
                self._start_goal(self._goal_text(followup))
            if command:
                self.submit(command)
            if state["phase"] == "waiting" or (state["phase"] == "done" and not state.get("queued_tasks")):
                return state
            dirty = [x for x in [state["lead"], *state["tasks"], *state.get("peer_requests", [])]
                     if x["status"] in ("running", "error")]
            if dirty:
                if not retry:
                    raise WorkflowError("A turn was interrupted or failed. Inspect its status, then use orchestra resume --retry in its workspace.")
                for item in dirty:
                    if item["status"] == "running":
                        interrupt_usage(state, item)
                    item["status"] = "ready"
                    if item is not state["lead"]:
                        item["recovery_pending"] = True
                state["error"] = None
                state.pop("dispatch_waits", None)
                self.event("retry", "Retrying unconfirmed turns and reusing completed deliveries")
            if state["phase"] == "workers":
                restore_recheck_inputs(state["tasks"])
            providers = dict.fromkeys([state["backend"], *state.get("worker_backends", {}).values()])
            try:
                self.backends = {name: self._open_backend(name, driver_lock.fileno()) for name in providers}
            except WorkflowError as exc:
                state["error"] = str(exc)
                self.event("error", str(exc))
                raise
            try:
                while True:
                    with interaction(self) if interaction else nullcontext():
                        while True:
                            with self.guard:
                                if state["phase"] == "done" and state.get("queued_tasks"):
                                    self.report(dict(kind="prior_conclusion", text=state["result"]))
                                    self._start_goal(state["queued_tasks"].pop(0))
                                phase = state["phase"]
                            if phase == "lead":
                                self._lead()
                            elif phase == "workers":
                                self._workers()
                            else:
                                break
                    # An Enter arriving as a turn ended may have reopened it or queued work.
                    if state["phase"] == "waiting" or (state["phase"] == "done" and not state.get("queued_tasks")):
                        return state
            except KeyboardInterrupt:
                self._cancel()
                state.pop("dispatch_waits", None)
                self.event("interrupted", "Driver interrupted. Run state saved.")
                raise

    def _hold_rework(self, reason, *, resume_phase, proposal=None, task_id=None, outstanding=False):
        state = self.state
        options = ["Stop this assignment", "Run the proposed batch once" if proposal else "Continue this task once"]
        if proposal:
            reason += " Proposed workers: " + ", ".join(job["worker"] for job in proposal["jobs"]) + "."
        text = "Automatic work paused. " + reason
        state["rework_hold"] = dict(resume_phase=resume_phase, proposal=proposal, task_id=task_id, outstanding=outstanding)
        state["questions"].append(dict(id=f"Q{len(state['questions']) + 1}", text=text, options=options,
                                       recommendation=options[0], answer=None, kind="rework"))
        state.pop("dispatch_waits", None)
        state["phase"] = "waiting"
        self.event("ask", text)

    def _answer(self, question_id, text, remember, remember_project=None):
        state = self.state
        if state["phase"] != "waiting" or state["questions"][-1]["id"] != question_id:
            raise WorkflowError("This question has already been answered or is not the current open question")
        if remember_project is not None and remember is not None:
            raise WorkflowError("Choose either a backend preference or a project preference")
        rule = remember if remember_project is None else remember_project
        if not text.strip() or (rule is not None and not rule.strip()):
            raise WorkflowError("Enter a decision and a nonempty preference if you want to save one")
        question = state["questions"][-1]
        text = text.strip()
        if text.isascii() and text.isdigit() and len(text) < 5:
            number = int(text)
            if 1 <= number <= len(question["options"]):
                text = question["options"][number - 1]
        hold = state.get("rework_hold")
        details = {}
        if hold:
            if rule is not None or text not in question["options"]:
                raise WorkflowError("Choose 1 to stop or 2 to continue once. Rework approval applies only to this decision.")
            stop, _ = question["options"]
            if text != stop:
                proposal = hold["proposal"]
                if proposal:
                    planned = validate_lead(proposal, state)
                    commit_jobs(state, planned)
                    details.update(affected=list(planned), evidence_repair=hold["outstanding"])
                if hold["task_id"]:
                    details["rework_task"] = hold["task_id"]
                details["rework_approved"] = True
            del state["rework_hold"]
            if text == stop:
                question.update(answer=text, answered_at=now())
                for item in [*state["tasks"], *state.get("peer_requests", [])]:
                    if item["status"] in ("ready", "waiting_peer"):
                        item["status"] = "cancelled"
                result = "Assignment stopped at the operator's request. Completed deliveries are available in the handoff."
                state.update(phase="done", result=result, acceptance_status="incomplete")
                self.event("finish", result, question=question_id, acceptance_status="incomplete")
                return
        question.update(answer=text, remember=rule, answered_at=now())
        if remember_project is not None:
            question["remember_scope"] = "project"
        state["phase"] = hold["resume_phase"] if hold else "lead"
        self.event("decision", text, question=question_id, **details)

    def _open_backend(self, name, driver_fd):
        if self.injected_backend is not None:
            return self.injected_backend
        if name == "demo":
            return Demo()
        adapter = {"codex": Codex, "agy": Antigravity}.get(name)
        if adapter is None:
            raise WorkflowError(f"Unknown backend for this saved team: {name}")
        return adapter(driver_fd=driver_fd)

    def _cancel(self):
        adapters = self.backends.values() if self.injected_backend is None else (self.injected_backend,)
        for adapter in adapters:
            adapter.cancel()

    def _provider(self, worker=None):
        return self.state.get("worker_backends", {}).get(worker, self.state["backend"])

    def _context(self, provider):
        state = self.state
        return dict(workspace=state["workspace"], sandbox=state["sandbox"],
                    preferences=self.store.preferences(state, provider, driver_locked=True))

    def _notify(self, owner, actor, provider, task_id, kind, value):
        with self.guard:
            if kind == "thread":
                if owner.get("thread") and owner["thread"] != value:
                    raise WorkflowError(f"The thread ID changed for {actor}")
                if not owner.get("thread"):
                    members = [(None, self.state["lead"]), *self.state["workers"].items()]
                    if any(member is not owner and self._provider(name) == provider and member.get("thread") == value
                           for name, member in members):
                        raise WorkflowError(f"The provider returned another team member's session for {actor}")
                    owner["thread"] = value
                    self.event("thread", f"Started a session for {actor}", actor=actor, thread=value)
            elif kind == "usage":
                # Publish counters with the next state transition, including a failed turn.
                record_usage(self.state, actor, provider, task_id is not None, value)
            elif kind in ("activity", "long_command") and task_id is not None:
                if kind == "long_command":
                    heading, output = value
                    note = "[Earlier output omitted]"
                    if self.state.get("keep_command_logs"):
                        try:
                            log_id = save_output(self.store.directory(self.state["id"]), task_id, heading, output)
                            note = f"[Saved output: /logs {task_id} {log_id}]"
                        except OSError:
                            note = "[Could not save command output. Showing the end.]"
                    value = f"{heading}\n{note}\n{output[-COMMAND_PREVIEW:]}".rstrip()
                self.store.trace(self.state["id"], actor, dict(at=now(), task=task_id, text=value))
            elif kind == "permission":
                self.event(kind, f"{actor}: {value}", actor=actor, task=task_id)
            elif kind == "subagent":
                self.event("subagent", f"{actor} used a native subagent tool", actor=actor, task=task_id, detail=value)

    def _messages(self):
        return [m for m in self.state.get("operator_messages", []) if m["assignment"] == len(self.state["goals"])]

    def _lead(self, live=False):
        state = self.state
        lead = state["lead"]
        with self.guard:
            messages = self._messages()
            lead["status"] = "running"
            reviewing = live or any(not m["reviewed"] for m in messages)
            self.event("review" if reviewing else "lead", "The lead is reviewing your update" if reviewing else "The lead is working on your task")
            provider = self._provider()
            context = self._context(provider)
            context.update(workers=list(state["workers"]), team_size=state.get("team_size"),
                           operator_updates=[m["text"] for m in messages if not live or not m["reviewed"]])
            if state.get("worker_backends"):
                context["worker_backends"] = state["worker_backends"]
            context["evidence_review"] = review_issues(state, live=live)
            if live:
                context["live_review"] = [dict(id=t["id"], worker=t["worker"], status=t["status"], inputs=list(t["inputs"]),
                                                instruction=t["instruction"], constraints=list(t.get("constraints", [])),
                                                checkpoint=(t.get("checkpoint") or {}).get("summary"))
                                          for t in state["tasks"] if t.get("assignment", 1) == len(state["goals"])]
            context.update(lead_history(state), decisions=decisions(state))
        recalled = set()
        gave_feedback = False
        try:
            while True:
                reply = self.backends[provider].turn("lead", lead["thread"], context,
                                                     lambda k, v: self._notify(lead, "lead", provider, None, k, v))
                with self.guard:
                    if len(self._messages()) != len(messages) or (not live and state["phase"] != "lead"):
                        lead["status"] = "ready"
                        self.event("replan", "The lead will incorporate the newer input before dispatch")
                        return
                    try:
                        planned = validate_lead(reply, state, live)
                        if reply["action"] == "recall":
                            refs = reply["references"]
                            if not set(refs).difference(recalled):
                                raise WorkflowError("The requested records have already been returned in this planning turn.")
                            context["recalled"] = recall(state, refs)
                            assignments = {int(ref[1:]): context["recalled"][ref] for ref in refs if ref.startswith("A")}
                            sources = {ref for ref in refs if ref.startswith("T")}
                            for task in state["tasks"]:
                                assignment = assignments.get(task.get("assignment", 1))
                                if assignment is not None and task["status"] == "done":
                                    assignment.setdefault("deliveries", {})[task["id"]] = task["worker"]
                                    sources.add(task["id"])
                            context["recalled_evidence_review"] = review_issues(state, sorted(sources))
                            recalled.update(refs)
                            self.event("recall", "Read saved records " + ", ".join(refs), references=refs)
                            continue
                    except WorkflowError as exc:
                        if not gave_feedback:
                            gave_feedback = True
                            context["plan_feedback"] = str(exc)
                            continue
                        if live:
                            for m in messages:
                                m["reviewed"] = True
                            lead["status"] = "ready"
                            self.event("rejected", str(exc))
                            return
                        raise
                    for m in messages:
                        m["reviewed"] = True
                    lead["status"] = "ready"
                    action, message = reply["action"], reply["message"]
                    details = {"affected": list(planned)} if planned else {}
                    if action in ("delegate", "adjust"):
                        outstanding = bool(context["evidence_review"])
                        reason = rework_reason(state, planned, outstanding)
                        if reason:
                            if live:
                                self.event("rejected", "Repeated dispatch skipped. " + reason)
                            else:
                                self._hold_rework(reason, resume_phase="workers", proposal=reply, outstanding=outstanding)
                            return
                        if outstanding:
                            details["evidence_repair"] = True
                        commit_jobs(state, planned)
                        state["phase"] = "workers"
                    elif action == "ask":
                        state["questions"].append(dict(id=f"Q{len(state['questions'])+1}", text=message, assignment=len(state["goals"]),
                                                       options=reply["options"], recommendation=reply["recommendation"], answer=None))
                        state["phase"] = "waiting"
                    elif action == "finish_incomplete":
                        message = "Assignment incomplete. Outstanding checks:\n" + describe_issues(review_issues(state)) + "\n\n" + message
                        state.update(phase="done", result=message, acceptance_status="incomplete")
                    else:
                        state.update(phase="done", result=message)
                    if not live:
                        state["error"] = None
                    event_kind = "finish" if action == "finish_incomplete" else action
                    if action == "finish_incomplete":
                        details["acceptance_status"] = "incomplete"
                    self.event("adjusted" if live else event_kind, message, **details)
                    return
        except _DriverFailure:
            raise
        except Exception as exc:
            with self.guard:
                lead["status"] = "error"
                state["error"] = str(exc)
                self.event("error", f"Lead session failed: {exc}")
            raise WorkflowError(str(exc)) from exc

    def _workers(self):
        state = self.state
        limit = state["team_size"] if state.get("team_size") is not None else 4
        pool = ThreadPoolExecutor(max_workers=limit + 1)
        futures, errors = {}, []
        turns = Counter()
        cursor = 0
        granted_task = None

        def start(actor, reservation, fn, *args):
            future = pool.submit(fn, *args)
            futures[future] = (actor, reservation)
            future.add_done_callback(lambda _: self.wakeup.set())

        try:
            while True:
                self.wakeup.clear()
                for future in list(futures):
                    if future.done():
                        del futures[future]
                        try:
                            future.result()
                        except Exception as exc:
                            errors.append(str(exc))
                with self.guard:
                    if self.driver_failure is not None:
                        raise self.driver_failure
                    # Reconstruct the allowance on resume and consume only newly saved events on wakeup.
                    for event in state["events"][cursor:]:
                        kind = event["kind"]
                        if kind == "work":
                            turns[event.get("task")] += 1
                            if event.get("task") == granted_task:
                                granted_task = None
                        elif kind == "decision" and event.get("rework_approved"):
                            granted_task = event.get("rework_task")
                            if granted_task:
                                turns[granted_task] = MAX_AUTOMATIC_WORKER_TURNS - 1
                        elif kind in ("decision", "followup"):
                            turns.clear()
                            granted_task = None
                    cursor = len(state["events"])
                    active = len(futures)
                    busy = dict(futures.values())
                    by_id = {t["id"]: t for t in state["tasks"]}
                    done = {tid for tid, task in by_id.items() if task["status"] == "done"}
                    submitted = {reservation[0] for reservation in busy.values() if reservation}
                    held = next((t for t in state["tasks"] if t["status"] == "ready" and t["id"] not in submitted
                                 and turns[t["id"]] >= MAX_AUTOMATIC_WORKER_TURNS and done.issuperset(t["inputs"])), None)
                    review = any(not m["reviewed"] for m in self._messages())
                    if review and (not held or granted_task) and None not in busy and state["lead"]["status"] != "error":
                        start(None, None, self._lead, True)
                        busy[None] = None
                    requests = state.get("peer_requests", [])
                    previous = state.get("dispatch_waits", {})
                    waits = {}
                    for peer, records in ((True, requests), (False, state["tasks"])):
                        for item in records:
                            name = item["worker"]
                            if held and (peer or item["id"] != granted_task or review or errors):
                                continue
                            if item["status"] != "ready" or (name in busy and busy[name][0] == item["id"]):
                                continue
                            target = by_id[item["target_task"]] if peer else item
                            claims = target.get("resources", {})
                            pending = [] if peer else [ref for ref in item["inputs"] if ref not in done]
                            reason = ("waiting for " + ", ".join(pending) if pending else
                                      _dispatch_wait(name, claims, busy, limit, state["workspace"]))
                            if reason:
                                prior = previous.get(item["id"], {})
                                waits[item["id"]] = prior if prior.get("reason") == reason else dict(reason=reason, since=now())
                                continue
                            reservation = (item["id"], claims)
                            start(name, reservation, self._worker, item, peer, target.get("revision", 0))
                            busy[name] = reservation
                    if waits != previous:
                        if waits:
                            state["dispatch_waits"] = waits
                        else:
                            del state["dispatch_waits"]
                        # A newly scheduled turn publishes the waits with its start
                        # event under this same lock, before it calls the backend.
                        if len(futures) == active:
                            self._save()
                    if not futures:
                        if errors:
                            raise WorkflowError(" / ".join(errors))
                        if held:
                            name, tid = held["worker"], held["id"]
                            reason = f"{tid} ({name}) reached its automatic turn limit before delivering a result."
                            self._hold_rework(reason, resume_phase="workers", task_id=tid)
                            return
                        if any(t["status"] not in ("done", "cancelled") for t in [*state["tasks"], *requests]):
                            raise WorkflowError("No task can advance. Inspect worker dependencies and peer requests.")
                        state.update(phase="lead", error=None)
                        self.event("collected", "The lead received all deliveries from this batch")
                        return
                self.wakeup.wait()
        except (KeyboardInterrupt, _DriverFailure):
            self._cancel()
            raise
        finally:
            pool.shutdown(wait=True, cancel_futures=True)

    def _worker(self, item, peer, scheduled_revision):
        state = self.state
        name = item["worker"]
        actor = state["workers"][name]
        exchange = dict(request=item["id"], recipient=item["source"]) if peer else {}
        try:
            with self.guard:
                by_id = {t["id"]: t for t in state["tasks"]}
                task = by_id[item["target_task"]] if peer else item
                if scheduled_revision != task.get("revision", 0):
                    # The new turn must obtain its revised reservations before starting.
                    return
                if not peer and any(by_id[tid]["status"] != "done" for tid in task["inputs"]):
                    return
                revision = task.get("revision", 0)
                item["status"] = "running"
                sources = " (from " + ", ".join(task["inputs"]) + ")" if task["inputs"] else ""
                if peer:
                    self.event("peer_work", f"{name} is answering {item['id']}", actor=name, task=task["id"], **exchange)
                else:
                    self.event("work", f"{task['id']} -> {name}{sources}: {task['instruction']}",
                               actor=name, task=task["id"], inputs=task["inputs"])
                provider = self._provider(name)
                ctx = self._context(provider)
                ctx.update(worker_history(state, [task, *(by_id[tid] for tid in task["inputs"])]))
                if item.get("recovery_pending"):
                    ctx["recovery"] = dict(turn_id=item["id"], task_revision=revision, guidance=WORKER_RETRY_GUIDANCE)
                assignment = len(state["goals"])
                inbox = [n for n in state.get("worker_notices", []) if n["assignment"] == assignment
                         and n["recipient"] == name and not n["received"]]
                if inbox:
                    ctx["notices"] = [{key: n[key] for key in ("id", "sender", "source_task", "source_revision", "text")}
                                      for n in inbox]
                assigned = [] if peer else task.get("acceptance", [])
                owners = task.get("output_verifiers", {})
                criteria = [c for c in assigned if c["criterion"] not in owners]
                delegated = [c for c in assigned if c["criterion"] in owners]
                if delegated:
                    ctx["output_verifiers"] = owners
                if criteria:
                    ctx["acceptance"] = criteria
                if task.get("resources"):
                    ctx["resources"] = task["resources"]
                ctx.update(worker=name, task_id=task["id"], instruction=task["instruction"], peers=list(state["workers"]),
                           constraints=list(task.get("constraints", [])), checkpoint=task.get("checkpoint"),
                           inputs=[dict(id=tid, worker=by_id[tid]["worker"], result=by_id[tid]["result"],
                                        **({"verification": by_id[tid]["verification"]} if by_id[tid].get("verification") else {}))
                                   for tid in task["inputs"] if by_id[tid]["status"] == "done"],
                           peer_replies=[dict(id=m["id"], worker=m["worker"], question=m["question"], result=m["result"])
                                         for m in state.get("peer_requests", []) if m["requester"] == task["id"] and m["status"] == "done"])
                available = ()
                requested = ()
                if peer:
                    ctx["peer_request"] = dict(id=item["id"], requester=item["source"], question=item["question"],
                                               evidence=item["evidence"], own_delivery=task.get("result"))
                elif task.get("supersedes"):
                    previous = task["supersedes"]
                    newer = replacements(state["tasks"])
                    ctx["recheck"] = dict(task=previous, peer_sources=[
                        dict(worker=m["worker"], question=m["question"], previous_task=m["target_task"],
                             current_task=current_source(m["target_task"], newer))
                        for m in state.get("peer_requests", []) if m["requester"] == previous and m["status"] == "done"])
                elif not assigned and (ctx["checkpoint"] or {}).get("outcome") != "use_delivery":
                    request = task.get("input_request", {})
                    if request.get("revision") == revision:
                        requested = request["ids"]
                    available = defer_evidence(ctx, requested)
            before = snapshot(criteria, state) if criteria else None
            reply = self.backends[provider].turn("worker", actor["thread"], ctx,
                                                 lambda k, v: self._notify(actor, name, provider, task["id"], k, v))
            validate_worker(reply, available)
            # Notices go only to their recipients, including when others consume this delivery.
            reply = dict(reply)
            references = reply.pop("references", [])
            outgoing = reply.pop("notices", [])
            records = []
            output_snapshot = None
            if assigned and reply["outcome"] in ("done", "needs_input"):
                after = snapshot(assigned, state)
                if criteria:
                    records = record_checks(criteria, reply, before, after, state["workspace"])
                if delegated:
                    output_snapshot = dict(files={path: after[0][path] for c in delegated for path in c["files"]},
                                           decisions={qid: after[1][qid] for c in delegated for qid in c["decisions"]})
            with self.guard:
                if revision != task.get("revision", 0):
                    if peer:
                        item["status"] = "ready"
                        self.event("recheck", f"{name} will answer {item['id']} using the revised task",
                                   actor=name, task=task["id"], **exchange)
                    else:
                        task["status"] = "ready"
                        if reply["outcome"] != "read_inputs":
                            task["checkpoint"] = reply
                        self.event("recheck", f"{name} will verify its work with the updated constraints", actor=name, task=task["id"])
                    return
                if reply["outcome"] == "read_inputs":
                    # A lookup consumes a turn but does not acknowledge notices or a retry.
                    task.update(status="ready", input_request=dict(revision=revision, ids=[*requested, *references]))
                    self.event("read_inputs", f"{name} requested evidence from " + ", ".join(references),
                               actor=name, task=task["id"], references=references)
                    return
                notices = plan_notices(state, assignment, task, outgoing)

                def accept_turn(kind, text, **details):
                    # Acknowledge recovery and notices in the same snapshot as the accepted reply.
                    item.pop("recovery_pending", None)
                    if notices:
                        state.setdefault("worker_notices", []).extend(notices)
                    for notice in inbox:
                        notice.update(received=True, received_task=task["id"])
                    self.event(kind, text, **details)

                if peer:
                    if reply["outcome"] not in ("done", "needs_input"):
                        raise WorkflowError("A peer reply must return available findings or explain what is missing.")
                    item.update(status="done", result=reply, source_revision=revision, error=None)
                    by_id[item["requester"]]["status"] = "ready"
                    accept_turn("peer_reply", f"{name} -> {item['source']}  {reply['summary']}", actor=name, task=task["id"],
                                **exchange)
                    return
                if reply["outcome"] == "use_delivery":
                    target = reply["peer"].strip()
                    try:
                        source = delivery_input(state, task, target)
                    except WorkflowError as exc:
                        # Let the lead resolve an impossible dependency using the worker's partial evidence.
                        reason = f"{reply['summary']} (requested from {target}). {exc}"
                        reply = dict(outcome="needs_input", peer="", summary=reason, evidence=reply["evidence"])
                    else:
                        task.update(status="ready", inputs=[*task["inputs"], source], checkpoint=reply)
                        accept_turn("use_delivery", f"{task['id']} requested the delivery of {source} from {target}",
                                    actor=name, task=task["id"], source_task=source, recipient=target)
                        return
                if reply["outcome"] == "ask_peer":
                    target = reply["peer"].strip()
                    if target == name or target not in state["workers"]:
                        raise WorkflowError("Choose a distinct named teammate for a peer request")
                    try:
                        target_id = peer_target(state, task, target)
                    except WorkflowError as exc:
                        reply = dict(outcome="needs_input", peer="", summary=f"{reply['summary']} ({target}). {exc}",
                                     evidence=reply["evidence"])
                    else:
                        requests = state.setdefault("peer_requests", [])
                        msg = dict(id=f"P{len(requests)+1}", requester=task["id"], source=name, worker=target,
                                   target_task=target_id, question=reply["summary"], evidence=reply["evidence"], status="ready")
                        requests.append(msg)
                        task.update(status="waiting_peer", checkpoint=reply)
                        accept_turn("peer_ask", f"{name} -> {target}  {reply['summary']}", actor=name, task=task["id"],
                                    request=msg["id"], recipient=target)
                        return
                if reply["outcome"] == "checkpoint":
                    if task.get("checkpoint") == reply:
                        raise WorkflowError("A worker repeated its checkpoint without new evidence.")
                    task.update(status="ready", checkpoint=reply)
                    accept_turn("checkpoint", reply["summary"], actor=name, task=task["id"], evidence=reply["evidence"])
                else:
                    if criteria:
                        task["verification"] = records
                    if output_snapshot is not None:
                        task["output_snapshot"] = output_snapshot
                    task.pop("input_request", None)
                    task.update(status="done", result=reply, error=None)
                    accept_turn("delivered", f"{task['id']} <- {name}: {reply['summary']}", actor=name, task=task["id"])
        except _DriverFailure:
            raise
        except Exception as exc:
            with self.guard:
                item.update(status="error", error=str(exc))
                state["error"] = f"{item['id']}: {exc}"
                self.event("error", state["error"], actor=name, task=item["id"], **exchange)
            raise
