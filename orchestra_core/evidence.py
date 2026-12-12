"""Bind declared acceptance checks to their inputs and retain their history."""
import hashlib
import os
import stat
import subprocess
from collections import defaultdict, deque
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from .store import WorkflowError


HASH_CHUNK_SIZE = 1024 * 1024


def _parts(name):
    pieces = name.split("/")
    if "\x00" in name or Path(name).is_absolute() or set(pieces) & {"", ".", ".."}:
        raise WorkflowError("Acceptance files must be relative workspace file paths.")
    return pieces


def validate_contract(criteria, state):
    labels = set()
    answered = {q["id"] for q in state.get("questions", []) if q.get("answer") and q.get("kind") != "rework"}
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
            for chunk in iter(lambda: stream.read(HASH_CHUNK_SIZE), b""):
                digest.update(chunk)
            after = os.fstat(file_fd)
            if (before.st_size, before.st_ctime_ns) != (after.st_size, after.st_ctime_ns):
                raise WorkflowError(f"Acceptance input changed while hashing: {name}")
            return digest.hexdigest(), after.st_size
    except FileNotFoundError:
        return "missing", 0
    finally:
        os.close(fd)


def _read_versions(workspace, names, versions):
    def measure(name):
        try:
            return _file_version(workspace, name)
        except (OSError, WorkflowError):
            return None, 0

    pending = list(dict.fromkeys(name for name in names if name not in versions))
    for index, name in enumerate(pending):
        versions[name], size = measure(name)
        # Small receipt files are cheaper to hash inline. Only fan out after
        # measuring a large file and when at least two independent inputs remain.
        if size >= HASH_CHUNK_SIZE and len(pending) - index > 2:
            remaining = pending[index + 1:]
            with ThreadPoolExecutor(max_workers=min(4, len(remaining))) as pool:
                for path, (version, _) in zip(remaining, pool.map(measure, remaining)):
                    versions[path] = version
            break


def snapshot(criteria, state):
    answers = {q["id"]: q.get("answer") for q in state["questions"]}
    files = {}
    _read_versions(state["workspace"], (name for check in criteria for name in check["files"]), files)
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
    return {t["supersedes"]: t["id"] for t in tasks if t.get("supersedes") and t["status"] != "cancelled"}


def current_source(tid, newer):
    while tid in newer:
        tid = newer[tid]
    return tid


def _check_receipt(check, receipt, versions, answers, workspace):
    label = check["criterion"]
    if not receipt or receipt["outcome"] != "pass" or not receipt["observation"].strip():
        return [f"{label}: {receipt['outcome'] if receipt else 'not_run'}."]
    reasons = []
    if receipt.get("unstable"):
        reasons.append(f"{label}: inputs changed during the check.")
    _read_versions(workspace, (name for name in check["files"] if name not in receipt.get("unavailable", [])), versions)
    for name in check["files"]:
        if name in receipt.get("unavailable", []):
            reasons.append(f"{label}: could not verify file {name} during the check.")
            continue
        if versions[name] is None or receipt["files"].get(name) != versions[name]:
            reasons.append(f"{label}: file {name} changed or cannot be checked.")
    for qid in check["decisions"]:
        if not answers.get(qid) or receipt["decisions"].get(qid) != answers[qid]:
            reasons.append(f"{label}: decision {qid} changed.")
    return reasons


def _handoff_issues(task, check, receipt, verifier):
    published = task.get("output_snapshot", {})
    reasons = []
    for field in ("files", "decisions"):
        for key in check[field]:
            value = published.get(field, {}).get(key)
            if value is None or value != receipt[field].get(key):
                reasons.append(f"{check['criterion']}: {key} at delivery differs from the receipt on {verifier}.")
    return reasons


def _propagate(issues, causes, downstream, verification_users, routed):
    # A verifier's failing criterion already reaches each writer that delegated that
    # criterion. Sending it back through all of that verifier's proof links would
    # invalidate independent checks. Its failed prerequisites must cross those links.
    pending = deque()
    seen = set()
    for tid, owner, reason in causes:
        origin = owner if owner in verification_users else None
        if (tid, origin) not in seen:
            seen.add((tid, origin))
            pending.append((tid, origin, reason))
    while pending:
        source, origin, reason = pending.popleft()
        consumers = downstream[source]
        if source != origin and source in verification_users:
            consumers = (*consumers, *verification_users[source])
        for consumer in consumers:
            if (consumer, origin) in seen:
                continue
            seen.add((consumer, origin))
            inherited = f"Input {source} needs rechecking: {reason}"
            if consumer not in issues:
                issues[consumer] = [inherited]
            elif consumer in routed and origin not in routed[consumer]:
                # Repairing this writer's assigned check alone cannot clear its inputs.
                del routed[consumer]
                issues[consumer].append(inherited)
            pending.append((consumer, origin, inherited))


def review_issues(state, task_ids=None, *, live=False):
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
    verification_users = defaultdict(set)
    causes = []
    routed = {}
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
        if reasons:
            causes.append((tid, None, reasons[0]))
        assigned = task.get("output_verifiers", {})
        owners_to_fix = set()
        delegated_failures = []
        observed = {c["criterion"]: c for c in task.get("verification", [])}
        for check in task.get("acceptance", []):
            label = check["criterion"]
            owner_id = tid
            if label in assigned:
                owner_id = current_source(assigned[label], newest)
                owner = tasks.get(owner_id)
                if not owner or check not in owner.get("acceptance", []):
                    errors = [f"{label}: {owner_id} has no matching acceptance scope."]
                elif live and owner["status"] in ("ready", "running", "waiting_peer") and not owner.get("supersedes"):
                    # An adjustment during the first verification is not a repair attempt.
                    continue
                elif owner["status"] != "done":
                    errors = [f"{label}: waiting for {owner_id} to verify the output."]
                else:
                    verification_users[owner_id].add(tid)
                    pending.append(owner_id)
                    receipt = next((r for r in owner.get("verification", []) if r["criterion"] == label), None)
                    receipt_errors = _check_receipt(check, receipt, versions, answers, state["workspace"])
                    if receipt_errors:
                        owners_to_fix.add(owner_id)
                        failures = [f"Output verification {owner_id} needs rechecking: {e}" for e in receipt_errors]
                        delegated_failures.extend(failures)
                        causes.append((tid, owner_id, failures[0]))
                    errors = (_handoff_issues(task, check, receipt, owner_id)
                              if receipt and receipt["outcome"] == "pass" else [])
            else:
                errors = _check_receipt(check, observed.get(label), versions, answers, state["workspace"])
            if errors:
                reasons.extend(errors)
                causes.append((tid, owner_id, errors[0]))
        if delegated_failures and not reasons:
            routed[tid] = owners_to_fix
        if reasons or delegated_failures:
            issues[tid] = reasons + delegated_failures

    _propagate(issues, causes, downstream, verification_users, routed)
    # When both parties are shown, report a failed check on the worker that can rerun it.
    reported = set(current) if task_ids is None else set()
    return {tid: issues[tid] for tid in current if tid in issues
            and not (tid in routed and routed[tid] <= reported)}


def describe_issues(issues):
    return "\n".join(f"{tid}: {' '.join(reasons)}" for tid, reasons in issues.items())
