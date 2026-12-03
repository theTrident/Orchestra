"""Access declarations shared by worker turns in one run."""
import re
from pathlib import Path

from .store import WorkflowError


def _path_key(workspace, name):
    try:
        return str((Path(workspace) / name).resolve())
    except (OSError, RuntimeError, ValueError) as exc:
        raise WorkflowError(f"Cannot resolve resource path {name!r}: {exc}") from exc


def _key(workspace, name):
    if not name.strip() or any(not ch.isprintable() for ch in name):
        raise WorkflowError("Resource names must contain printable text")
    if name.startswith("@"):
        if not re.fullmatch(r"@[\w.:-][\w./:-]*", name):
            raise WorkflowError("Use @name for a shared device or other named resource")
        return name
    if any(ch in name for ch in "*?[]"):
        raise WorkflowError("Declare a resource path or its parent directory instead of a glob")
    return _path_key(workspace, name)


def combine_resources(workspace, previous, requested, checked_files=()):
    """An adjustment retains earlier ownership and may add or upgrade access."""
    claims = {}
    for mode in ("write", "read"):
        keys = set(previous.get(mode, ()))
        keys.update(_key(workspace, name) for name in requested.get(mode, ()))
        if mode == "read":
            keys.update(_path_key(workspace, name) for name in checked_files)
            keys.difference_update(claims["write"])
        claims[mode] = sorted(keys)
    return claims


def _overlap(left, right):
    if left == right:
        return True
    if left.startswith("@") or right.startswith("@"):
        return False
    return Path(left).is_relative_to(right) or Path(right).is_relative_to(left)


def resource_conflict(requested, held):
    """Return the first conflicting access pair in requested, held order."""
    for want, owner in (("write", "write"), ("write", "read"), ("read", "write")):
        for path in requested.get(want, ()):
            for occupied in held.get(owner, ()):
                if _overlap(path, occupied):
                    return want, path, owner, occupied
    return None


def conflicts(left, right):
    return resource_conflict(left, right) is not None
