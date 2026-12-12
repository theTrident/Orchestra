"""Atomic run snapshots and one active driver per run."""
import fcntl
import json
import os
import re
import tempfile
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path


WORKER_NAME = re.compile(r"[\w-]{1,48}")


class WorkflowError(Exception):
    pass


class StaleDraft(WorkflowError):
    """A draft was started for an assignment that has since finished."""


def validate_agy_options(sandbox, team_size):
    if sandbox:
        raise WorkflowError("Antigravity cannot enforce the requested Codex sandbox level. "
                            "Omit --sandbox to use Antigravity's native terminal sandbox, or select Codex for every session.")
    if team_size == 0:
        raise WorkflowError("Antigravity has no session option to disable all native subagents. "
                            "Use --backend codex --solo for strict solo execution, or omit --solo for Antigravity.")


def now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def write_json(path, data):
    fd, temp = tempfile.mkstemp(prefix=".save-", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            stream.write(json.dumps(data, ensure_ascii=False, separators=(",", ":")))
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temp, path)
        directory = os.open(path.parent, os.O_RDONLY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
    finally:
        Path(temp).unlink(missing_ok=True)


class Store:
    def __init__(self, root=None):
        configured = root or os.environ.get("ORCHESTRA_HOME") or os.environ.get("TT_WORKFLOW_HOME")
        if configured:
            roots = [Path(configured).expanduser().resolve()]
        else:
            base = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local/state").expanduser()
            current, previous = ((base / name).resolve() for name in ("orchestra", "tt-workflow"))
            # Keep a legacy installation writable in place, including from its old CLI.
            roots = [current, previous]
            if not current.exists() and previous.is_dir() and any(previous.iterdir()):
                roots.reverse()
        self.root = roots[0]
        self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
        # Version 1 opens every run in the root as Codex or demo.
        self.agy_runs = self.root / "antigravity"
        # Older drivers assume one provider per run. Keep explicitly routed teams out of their search paths.
        self._run_roots = tuple(dict.fromkeys(path for base in roots
                                              for path in (base, base / "antigravity", base / "named-teams")))
        self._preference_cache = {}

    def directory(self, run_id):
        if not re.fullmatch(r"[a-f0-9]{12}", run_id):
            raise WorkflowError("Invalid run ID")
        matches = [root / run_id for root in self._run_roots if (root / run_id).is_dir()]
        if not matches:
            raise WorkflowError(f"Run {run_id} was not found")
        if len(matches) > 1:
            raise WorkflowError(f"Run {run_id} occurs in both storage directories")
        return matches[0]

    def create(self, goal, workspace, backend, sandbox=None, team_size=None, *, worker_backends=None, keep_command_logs=False):
        workspace = Path(workspace).expanduser().resolve()
        if not workspace.is_dir():
            raise WorkflowError(f"Workspace does not exist: {workspace}")
        if not goal.strip():
            raise WorkflowError("Enter a task for the lead session")
        if team_size is not None and (type(team_size) is not int or team_size < 0):
            raise WorkflowError("Choose solo mode or a positive number of workers")
        if worker_backends:
            if backend not in ("codex", "agy") or any(p not in ("codex", "agy") for p in worker_backends.values()):
                raise WorkflowError("Choose codex or agy for a named team")
            if not all(WORKER_NAME.fullmatch(name) for name in worker_backends):
                raise WorkflowError("Invalid worker name. Use up to 48 letters, digits, underscores or hyphens.")
            if team_size is not None and team_size != len(worker_backends):
                raise WorkflowError("The team size must match the number of named workers")
            team_size = len(worker_backends)
        if backend == "agy" or (worker_backends and "agy" in worker_backends.values()):
            validate_agy_options(sandbox, team_size)
        run_id = uuid.uuid4().hex[:12]
        parent = self.agy_runs if backend == "agy" else self.root
        if worker_backends:
            parent = self.root / "named-teams"
        parent.mkdir(mode=0o700, exist_ok=True)
        if any((root / run_id).exists() for root in self._run_roots):
            raise WorkflowError("The generated run ID already exists. Start the task again.")
        directory = parent / run_id
        directory.mkdir(mode=0o700)
        # A custom state home may live inside a checkout. Protect only this run.
        (directory / ".gitignore").write_text("*\n", encoding="utf-8")
        state = dict(id=run_id, backend=backend, workspace=str(workspace), sandbox=sandbox,
                     created=now(), updated=now(), goals=[goal.strip()], phase="lead",
                     lead={"thread": None, "status": "ready"}, workers={}, tasks=[],
                     questions=[], events=[], result=None, error=None)
        if team_size is not None:
            state["team_size"] = team_size
        if worker_backends:
            state["worker_backends"] = dict(worker_backends)
        if keep_command_logs:
            state["keep_command_logs"] = True
        self.save(state)
        return run_id

    def save(self, state):
        state["updated"] = now()
        write_json(self.directory(state["id"]) / "state.json", state)

    def trace_path(self, run_id, actor):
        if not WORKER_NAME.fullmatch(actor):
            raise WorkflowError("Invalid worker name")
        return self.directory(run_id) / ("activity-" + actor + ".jsonl")

    def trace(self, run_id, actor, item):
        with self.trace_path(run_id, actor).open("a", encoding="utf-8") as stream:
            stream.write(json.dumps(item, ensure_ascii=False) + "\n")

    def read(self, run_id):
        path = self.directory(run_id) / "state.json"
        try:
            state = json.loads(path.read_text(encoding="utf-8"))
            if (not isinstance(state, dict) or state.get("id") != run_id
                    or not all(isinstance(state.get(k), str) for k in ("created", "backend", "workspace"))
                    or state.get("phase") not in ("lead", "workers", "waiting", "done")
                    or not isinstance(state.get("goals"), list) or not state["goals"]
                    or not isinstance(state.get("questions"), list)
                    or not all(isinstance(q, dict) for q in state["questions"])):
                raise ValueError("Missing or invalid run ID, goals, or state fields")
        except (OSError, ValueError) as exc:
            raise WorkflowError(f"Cannot read run {run_id}: {exc}") from exc
        return state

    def runs(self, on_error=None, *, summaries=False):
        """For listings, release each run's history before reading the next snapshot."""
        records = []
        for root in self._run_roots:
            for path in root.glob("*/state.json"):
                try:
                    state = self.read(path.parent.name)
                except WorkflowError as exc:
                    if on_error:
                        on_error(exc)
                    continue
                if summaries:
                    state = dict(id=state["id"], created=state["created"], updated=state.get("updated"),
                                 backend=state["backend"], workspace=state["workspace"], phase=state["phase"],
                                 goals=state["goals"][-1:], error=bool(state.get("error")),
                                 acceptance_status=state.get("acceptance_status"))
                records.append(state)
        return sorted(records, key=lambda s: (s["created"], s["id"]), reverse=True)

    @contextmanager
    def lock(self, run_id):
        directory = self.directory(run_id)
        with (directory / "driver.lock").open("a") as stream:
            try:
                fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as exc:
                raise WorkflowError("This run already has an active driver. Use status to see its progress.") from exc
            # Only the retry lease is passed to turn supervisors. The observer lock
            # is released as soon as the process that publishes snapshots stops.
            with (directory / "driver.live").open("a") as live:
                fcntl.flock(live, fcntl.LOCK_EX)
                try:
                    yield stream
                finally:
                    (directory / "driver.live").unlink()

    @staticmethod
    def driver_active(directory):
        """Check the publisher without taking its retry lease."""
        try:
            live = (directory / "driver.live").open("rb")
        except FileNotFoundError:
            # Older drivers hold only driver.lock. Probing it with a shared
            # flock could make a concurrent resume fail its nonblocking lock.
            try:
                info = (directory / "driver.lock").stat()
                key = f"{os.major(info.st_dev):02x}:{os.minor(info.st_dev):02x}:{info.st_ino}"
                with open("/proc/locks", encoding="ascii") as locks:
                    for line in locks:
                        fields = line.split()
                        if fields[1:4] == ["FLOCK", "ADVISORY", "WRITE"] and fields[5] == key:
                            return True
                    return False
            except (FileNotFoundError, PermissionError):
                return None
        with live:
            try:
                fcntl.flock(live, fcntl.LOCK_SH | fcntl.LOCK_NB)
            except BlockingIOError:
                return True
            return False

    def preferences(self, state, provider=None, *, driver_locked=False):
        # Discover legacy snapshots and other drivers' changes on every turn. Only parse changed files.
        provider = provider or state["backend"]
        directories = {}
        for root in self._run_roots:
            for folder in root.glob("*"):
                if folder.is_dir():
                    # As with read(), an ID in two roots is ambiguous even if one directory is empty.
                    directories[folder.name] = None if folder.name in directories else folder
        refreshed = {}
        matches = []
        for run_id, directory in directories.items():
            if directory is None:
                continue
            try:
                path = directory / "state.json"
                info = path.stat()
                version = (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)
                entry = self._preference_cache.get(path)
                if entry is None or entry[0] != version:
                    # Only the driver holding this run's lock has its current snapshot.
                    run = state if driver_locked and run_id == state["id"] else self.read(run_id)
                    saved = [(q["remember"], q.get("remember_scope")) for q in run["questions"] if q.get("remember")]
                    entry = (version, run["workspace"], run["backend"], run["created"], saved)
            except (OSError, WorkflowError):
                continue
            refreshed[path] = entry
            _, workspace, backend, created, saved = entry
            if saved and workspace == state["workspace"]:
                matches.append((created, run_id, backend, saved))
        self._preference_cache = refreshed
        rules = []
        for _, _, backend, saved_rules in sorted(matches):
            for rule, scope in saved_rules:
                if (scope == "project" or backend == provider) and rule not in rules:
                    rules.append(rule)
        return rules
