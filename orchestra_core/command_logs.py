"""Bounded command output for read-only inspection of a worker task."""
import errno
import os
import re
import secrets
import stat
import tempfile
from pathlib import Path

from .store import WorkflowError


MAX_LOGS = 32
MAX_OUTPUT = 65536
MAX_HEADING = 2048
TASK_ID = r"T[1-9][0-9]*"
LOG_ID = r"[0-9a-f]{12}"
FILENAME = re.compile(rf"command-({TASK_ID})-({LOG_ID})\.log")
OMISSION = "\n[Middle of command output omitted]\n"


def _entries(directory):
    entries = []
    for path in directory.glob("command-*.log"):
        match = FILENAME.fullmatch(path.name)
        if match:
            try:
                info = path.lstat()
            except FileNotFoundError:
                continue  # Retention can run while an observer lists files.
            if stat.S_ISREG(info.st_mode):
                entries.append((info.st_mtime_ns, path, *match.groups()))
    return sorted(entries, reverse=True)


def recover_logs(directory):
    """The run's exclusive driver can discard an interrupted writer's unpublished output."""
    for path in directory.glob(".command-log-*.pending"):
        path.unlink(missing_ok=True)
    for _, path, _, _ in _entries(directory)[MAX_LOGS:]:
        path.unlink(missing_ok=True)


def save_output(directory: Path, task_id: str, heading: str, output: str) -> str:
    if not re.fullmatch(TASK_ID, task_id):
        raise WorkflowError("Use a task ID such as T1 for command logs.")
    if len(output) > MAX_OUTPUT:
        head = (MAX_OUTPUT - len(OMISSION)) // 2
        tail = MAX_OUTPUT - len(OMISSION) - head
        output = output[:head] + OMISSION + output[-tail:]
    heading = " ".join(heading[:MAX_HEADING].splitlines())
    fd, temp = tempfile.mkstemp(prefix=".command-log-", suffix=".pending", dir=directory)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", errors="replace") as stream:
            stream.write(heading + "\n" + output)
        while True:
            log_id = secrets.token_hex(6)
            destination = directory / f"command-{task_id}-{log_id}.log"
            try:
                os.link(temp, destination)
                break
            except FileExistsError:
                continue
    finally:
        Path(temp).unlink(missing_ok=True)
    # An older file can have the same timestamp on a coarse-grained filesystem.
    previous = [entry for entry in _entries(directory) if entry[1] != destination]
    for _, path, _, _ in previous[MAX_LOGS - 1:]:
        path.unlink(missing_ok=True)
    return log_id


def _read(path, *, heading_only=False):
    def open_regular(name, flags):
        return os.open(name, flags | os.O_NOFOLLOW | os.O_NONBLOCK)

    with open(path, encoding="utf-8", errors="replace", opener=open_regular) as stream:
        if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
            raise WorkflowError("The saved command log is not a regular file.")
        heading = stream.readline(MAX_HEADING + 1).rstrip("\n")
        return heading if heading_only else heading + "\n" + stream.read(MAX_OUTPUT)


def view_logs(directory: Path, task_id: str, log_id: str | None = None) -> str:
    if not re.fullmatch(TASK_ID, task_id):
        raise WorkflowError("Use a task ID such as T1 for command logs.")
    if log_id is not None:
        if not re.fullmatch(LOG_ID, log_id):
            raise WorkflowError("Use a 12-character command log ID from the task's list.")
        try:
            return _read(directory / f"command-{task_id}-{log_id}.log")
        except FileNotFoundError as exc:
            raise WorkflowError(f"No saved command log {log_id} for {task_id}. It may have expired.") from exc
        except OSError as exc:
            if exc.errno == errno.ELOOP:
                raise WorkflowError("The saved command log is not a regular file.") from exc
            raise
    rows = []
    for _, path, owner, entry_id in _entries(directory):
        if owner == task_id:
            try:
                rows.append(entry_id + "  " + _read(path, heading_only=True))
            except FileNotFoundError:
                continue
    if not rows:
        return f"No saved command logs for {task_id}."
    return "\n".join([f"Command logs for {task_id}", *rows])
