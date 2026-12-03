"""Bind declared acceptance checks to their inputs and retain their history."""
import hashlib
import os
import stat
import subprocess
from collections import defaultdict, deque
from pathlib import Path

from .store import WorkflowError


def _parts(name):
    pieces = name.split("/")
    if "\x00" in name or Path(name).is_absolute() or set(pieces) & {"", ".", ".."}:
        raise WorkflowError("Acceptance files must be relative workspace file paths.")
    return pieces


def validate_contract(criteria, state):
    labels = set()
    answered = {q["id"] for q in state.get("questions", []) if q.get("answer")}
    for check in criteria:
        label = check["criterion"]
        if not label.strip() or label in labels:
            raise WorkflowError("Give each required acceptance criterion a distinct, nonempty label.")
        labels.add(label)
        for name in check["files"]:
            _parts(name)
        if not set(check["decisions"]).issubset(answered):
            raise WorkflowError("Acceptance decisions must refer to answered question IDs.")


def _file_version(root, name):
    # Open each component relative to its parent. A symlink must never redirect a
    # digest outside the workspace. Only regular files have a content digest.
    parts = _parts(name)
    directory_flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    fd = os.open(root, directory_flags)
    try:
        for part in parts[:-1]:
            child = os.open(part, directory_flags, dir_fd=fd)
            os.close(fd)
            fd = child
        if not stat.S_ISREG(os.stat(parts[-1], dir_fd=fd, follow_symlinks=False).st_mode):
            raise WorkflowError(f"Acceptance input must be a regular file: {name}")
        file_fd = os.open(parts[-1], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
        with os.fdopen(file_fd, "rb") as stream:
            before = os.fstat(file_fd)
            if not stat.S_ISREG(before.st_mode):
                raise WorkflowError(f"Acceptance input must be a regular file: {name}")
            digest = hashlib.sha256()
            for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                digest.update(chunk)
            after = os.fstat(file_fd)
            if (before.st_size, before.st_ctime_ns) != (after.st_size, after.st_ctime_ns):
                raise WorkflowError(f"Acceptance input changed while hashing: {name}")
            return digest.hexdigest()
    except FileNotFoundError:
        return "missing"
    finally:
        os.close(fd)


def snapshot(criteria, state):
    files = {}
    answers = {q["id"]: q.get("answer") for q in state["questions"]}
    for check in criteria:
        for name in check["files"]:
            if name not in files:
                try:
                    files[name] = _file_version(state["workspace"], name)
                except (OSError, WorkflowError):
                    files[name] = None
    return files, answers


def _git_head(workspace):
    try:
        command = subprocess.run(["git", "-C", workspace, "rev-parse", "--verify", "HEAD"],
                                 text=True, capture_output=True, timeout=5)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return command.stdout.strip() if command.returncode == 0 else None


def record_checks(criteria, reply, before, after, workspace):
    observations = {c["criterion"]: c for c in reply.get("checks", [])}
    if len(observations) != len(reply.get("checks", [])) or observations.keys() - {c["criterion"] for c in criteria}:
        raise WorkflowError("Return at most one observation per assigned acceptance criterion.")
    head = _git_head(workspace) if after[0] else None
    records = []
    for check in criteria:
        label = check["criterion"]
        observed = observations.get(label) or dict(criterion=label, outcome="not_run", observation="No check reported.")
        record = dict(observed, files={name: after[0][name] for name in check["files"]},
                      decisions={qid: after[1].get(qid) for qid in check["decisions"]})
        if head and check["files"]:
            record["commit"] = head
        unavailable = [name for name in record["files"] if before[0][name] is None or after[0][name] is None]
        if unavailable:
            record["unavailable"] = unavailable
        if (any(before[0][name] != version for name, version in record["files"].items())
                or any(before[1].get(qid) != answer for qid, answer in record["decisions"].items())):
            record["unstable"] = True
        records.append(record)
    return records


def replacements(tasks):
    return {t["supersedes"]: t["id"] for t in tasks if t.get("supersedes")}


def current_source(tid, newer):
    while tid in newer:
        tid = newer[tid]
    return tid


def review_issues(state, task_ids=None):
    """Identify affected current deliveries. Unrelated historical checks stay cold."""
    tasks = {t["id"]: t for t in state["tasks"]}
    newest = replacements(tasks.values())
    current = list(task_ids) if task_ids is not None else [
        tid for tid, t in tasks.items() if tid not in newest and t["status"] == "done"
        and t.get("assignment", 1) == len(state["goals"])]
    peers = defaultdict(list)
    for message in state.get("peer_requests", []):
        if message.get("status") == "done" and "source_revision" in message:
            peers[message["requester"]].append(message)
    if not newest and not peers and not any(t.get("acceptance") for t in tasks.values()):
        return {}
    downstream = defaultdict(list)
    seen = set()
    pending = list(current)
    issues = {}
    versions = {}
    answers = {q["id"]: q.get("answer") for q in state.get("questions", [])}
    while pending:
        tid = pending.pop()
        if tid in seen:
            continue
        seen.add(tid)
        task = tasks[tid]
        reasons = [f"Superseded by {current_source(tid, newest)}."] if tid in newest else []
        sources = dict.fromkeys(ref for ref in task["inputs"] if ref != task.get("supersedes"))
        for message in peers.get(tid, []):
            source = message["target_task"]
            sources[source] = None
            if message["source_revision"] != tasks[source].get("revision", 0):
                reasons.append(f"Peer reply {message['id']} came from an earlier revision of {source}.")
        for source in sources:
            downstream[source].append(tid)
            pending.append(source)
            if source in newest:
                reasons.append(f"Input {source} was replaced by {current_source(source, newest)}.")
        observed = {c["criterion"]: c for c in task.get("verification", [])}
        for check in task.get("acceptance", []):
            label = check["criterion"]
            receipt = observed.get(label)
            if not receipt or receipt["outcome"] != "pass" or not receipt["observation"].strip():
                reasons.append(f"{label}: {receipt['outcome'] if receipt else 'not_run'}.")
                continue
            if receipt.get("unstable"):
                reasons.append(f"{label}: inputs changed during the check.")
            for name in check["files"]:
                if name in receipt.get("unavailable", []):
                    reasons.append(f"{label}: could not verify file {name} during the check.")
                    continue
                if name not in versions:
                    try:
                        versions[name] = _file_version(state["workspace"], name)
                    except (WorkflowError, OSError):
                        versions[name] = None
                if versions[name] is None or receipt["files"].get(name) != versions[name]:
                    reasons.append(f"{label}: file {name} changed or cannot be checked.")
            for qid in check["decisions"]:
                if not answers.get(qid) or receipt["decisions"].get(qid) != answers[qid]:
                    reasons.append(f"{label}: decision {qid} changed.")
        if reasons:
            issues[tid] = reasons
    # Peer replies may be reciprocal. Propagate each known failure once even
    # when the conversation contains cycles outside the scheduling graph.
    affected = deque(issues)
    while affected:
        source = affected.popleft()
        for consumer in downstream[source]:
            if consumer not in issues:
                issues[consumer] = [f"Input {source} needs rechecking: {issues[source][0]}"]
                affected.append(consumer)
    return {tid: issues[tid] for tid in current if tid in issues}


def describe_issues(issues):
    return "\n".join(f"{tid}: {' '.join(reasons)}" for tid, reasons in issues.items())
