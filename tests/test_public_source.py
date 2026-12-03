"""Check the files being distributed for local machine details and private run data."""
import ipaddress
import json
import os
import re
import socket
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
PROFILE = re.compile(r"(?i)(?:/(?:home|users|localhome)/|[a-z]:[/\\]+users[/\\]+)"
                     r"(?!example-user(?:[/\\]|\b))[a-z0-9_][\w.-]*")
TOOLS = re.compile(r"(?<![\w/])/(?:tools|localtools)/[\w.-]+/v?\d+\.\d+[\w.-]*/")
IP = re.compile(r"(?<![\w.])(?:\d{1,3}\.){3}\d{1,3}(?![\w.])")
LAN = tuple(map(ipaddress.ip_network, ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")))
MACHINE = re.compile(r"(?i)\b(?:desktop|laptop)-[a-z0-9]{6,}\b|"
                     r"\b[a-z0-9-]+\.(?:internal|lan|corp)\b")
PRIVATE_KEY = re.compile(r"^-----BEGIN (?:[A-Z0-9 ]+ )?PRIVATE KEY-----", re.MULTILINE)


def categories(path, data, hostname):
    findings = set()
    text = data.decode("utf-8", errors="replace")
    if path.name == ".env" or path.name.startswith(".env.") and path.suffix not in (".example", ".sample", ".template"):
        findings.add("local environment file")
    if PRIVATE_KEY.search(text):
        findings.add("private key")
    if path.suffix == ".json":
        try:
            record = json.loads(text)
        except ValueError:
            record = None
        if isinstance(record, dict) and {"workspace", "tasks", "workers", "lead", "events"} <= record.keys():
            findings.add("private run snapshot")
    # Check the published filename as well as its contents. Report categories, never matching text.
    text = str(path) + "\n" + text
    if PROFILE.search(text) or TOOLS.search(text):
        findings.add("machine-specific path")
    if MACHINE.search(text) or hostname and re.search(r"(?i)(?:@|://|\bssh\s+)" + re.escape(hostname) + r"(?![\w.-])", text):
        findings.add("local host reference")
    for match in IP.finditer(text):
        try:
            address = ipaddress.IPv4Address(match[0])
        except ValueError:
            continue
        # Network definitions and documentation examples can name an entire subnet.
        if any(address in network for network in LAN) and not any(
                text.startswith(str(network), match.start()) for network in LAN):
            findings.add("private network address")
            break
    return findings


def git(root, *args):
    return subprocess.check_output(["git", "-C", str(root), *args])


def public_files(root):
    if (root / ".git").exists():

        for entry in git(root, "ls-files", "--stage", "-z").split(b"\0"):
            if entry:
                metadata, name = entry.split(b"\t", 1)
                mode, oid, _ = metadata.split()
                if mode != b"160000":  # A submodule entry points to a commit in a separate repository.
                    yield Path(os.fsdecode(name)), git(root, "cat-file", "blob", oid.decode("ascii"))
        return
    # A source archive has no index. Inspect the shipped bytes and the targets of links.
    for path in root.rglob("*"):
        relative = path.relative_to(root)
        if "__pycache__" in relative.parts or path.suffix == ".pyc":
            continue
        if path.is_symlink():
            yield relative, os.fsencode(os.readlink(path))
        elif path.is_file():
            yield relative, path.read_bytes()


def findings(files):
    host = socket.gethostname().lower()
    if host in ("localhost", "localhost.localdomain"):
        host = ""
    for path, data in files:
        kinds = categories(path, data, host)
        if kinds:
            label = "[private filename]" if categories(path, b"", host) else str(path)
            yield label, sorted(kinds)


def outgoing_findings(root, revisions):
    commits = git(root, "rev-list", "--reverse", "--end-of-options", revisions, "--").splitlines()
    seen = set()
    for sha in commits:
        commit = sha.decode("ascii")
        message = git(root, "show", "-s", "--format=%an <%ae>%n%cn <%ce>%n%B", commit)
        files = [(Path("commit-message"), message)]
        changes = git(root, "diff-tree", "-m", "--root", "--no-renames", "--no-commit-id",
                      "--diff-filter=AMT", "-r", "--raw", "-z", commit).split(b"\0")
        for metadata, name in zip(changes[::2], changes[1::2]):
            _, mode, _, oid, _ = metadata.split()
            key = (name, oid)
            if mode != b"160000" and key not in seen:
                seen.add(key)
                files.append((Path(os.fsdecode(name)), git(root, "cat-file", "blob", oid.decode("ascii"))))
        for path, kinds in findings(files):
            yield commit[:12], path, kinds


class PublicSource(unittest.TestCase):
    def test_distribution_contains_no_private_machine_records(self):
        self.assertEqual(list(findings(public_files(ROOT))), [], "Review these files before publishing.")

    def test_staged_content_is_checked_after_the_working_copy_is_cleaned(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            subprocess.run(["git", "init", "-q", directory], check=True)
            doc = root / "notes.md"
            doc.write_text(str(Path("/home") / "private-account" / "work") + " https://" + "192.168." + "2.10/build")
            subprocess.run(["git", "-C", directory, "add", "notes.md"], check=True)
            doc.write_text("See src/example.py")
            scans = [categories(path, data, "example.invalid") for path, data in public_files(root)]
            self.assertEqual(scans, [{"machine-specific path", "private network address"}])
            subprocess.run(["git", "-C", directory, "add", "notes.md"], check=True)
            self.assertFalse(any(categories(p, data, "") for p, data in public_files(root)))

    def test_outgoing_commits_include_a_disclosure_removed_from_the_tip(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            git(root, "init", "-q")
            def commit(note):
                (root / "notes.md").write_text(note)
                git(root, "add", "notes.md")
                git(root, "-c", "user.name=Example", "-c", "user.email=example@example.invalid",
                    "commit", "-qm", "Update example")
            commit("Public baseline")
            baseline = git(root, "rev-parse", "HEAD").decode().strip()
            commit(str(Path("/home") / "fixture-private-login" / "checkout"))
            leaked = git(root, "rev-parse", "--short=12", "HEAD").decode().strip()
            commit("Public final text")
            self.assertEqual(list(findings(public_files(root))), [])
            self.assertEqual(list(outgoing_findings(root, baseline + "..HEAD")),
                             [(leaked, "notes.md", ["machine-specific path"])])


if __name__ == "__main__":
    if sys.argv[1:2] == ["--range"]:
        if len(sys.argv) != 3:
            sys.exit("Usage: python3 tests/test_public_source.py --range UPSTREAM..HEAD")
        found = list(outgoing_findings(ROOT, sys.argv[2]))
        for commit, path, kinds in found:
            print(f"{commit} {path} — {', '.join(kinds)}")
        if not found:
            print("Public source check passed for the selected commits.")
        sys.exit(bool(found))
    unittest.main()
