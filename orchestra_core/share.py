"""Format machine-local references in a handoff shared with another checkout."""
import ipaddress
import os
from pathlib import PurePosixPath, PureWindowsPath
import re
import socket
from urllib.parse import unquote, urlsplit


_ROOT = r"(?:/(?!/)|//(?=[\w.-]+/)|[A-Za-z]:[\\/]|\\\\)"
_PATH_CHAR = r"(?:\\ |[^\s<>\"'`\[\](),;|])"
_HOME = r"(?:/(?:home|Users)|/mnt/[a-z]/Users|[a-z]:[\\/]Users)[\\/][^/\\\n\"'`<>()\[\],;]+[\\/]"
_LAN_SUFFIXES = (".local", ".internal", ".lan", ".corp", ".localhost", ".home.arpa")
_HOST_NAME = r"[\w-]+(?:\.[\w-]+)*"
_LAN_NAME = r"(?<![\w./-])" + _HOST_NAME + "(?:" + "|".join(map(re.escape, _LAN_SUFFIXES)) + r")(?![\w-]|\.\w)"
_IPV4 = r"(?:\d{1,3}\.){3}\d{1,3}"
_IPV6 = r"(?=(?:[a-f\d]{0,4}:){2})[a-f\d:]{2,39}(?:\.\d{1,3}){0,3}(?:%[\w-]+)?(?!:)"
_ADDRESS = rf"(?<![\w.:])(?:{_IPV4}|{_IPV6})(?!\w|\.\d)"
_ENV_ID = re.compile(r"""(?<![\w-])((?:user(?:name)?|logname|hostname|computername)=)(?:"[^"\n]*"|'[^'\n]*'|[^\s,;]+)""", re.I)


def _private_ip(host):
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        return False
    return address.is_private or address.is_link_local or address.is_loopback


def _workspace_roots(workspace):
    if PureWindowsPath(workspace).drive:
        windows = PureWindowsPath(workspace)
        yield windows
        if len(windows.drive) == 2:
            yield PurePosixPath("/mnt", windows.drive[0].lower(), *windows.parts[1:])
    else:
        posix = PurePosixPath(workspace)
        yield posix
        if len(posix.parts) >= 3 and posix.parts[:2] == ("/", "mnt") and re.fullmatch("[a-z]", posix.parts[2]):
            yield PureWindowsPath(posix.parts[2] + ":/", *posix.parts[3:])


def portable_text(text, state):
    roots = [r for r in _workspace_roots(state["workspace"]) if r.is_absolute() and r.parts[1:]]
    # Include the literal root so unquoted workspace names containing spaces still match.
    forms = {re.escape(s) for r in roots for s in (str(r), r.as_posix())}
    prefixes = "|".join(sorted(forms, key=len, reverse=True))
    local_paths = [rf"{_HOME}{_PATH_CHAR}*", rf"{_ROOT}{_PATH_CHAR}+"]
    if prefixes:
        local_paths.insert(0, rf"(?:{prefixes})(?=$|[\\/\s,:;)`'\">\]]){_PATH_CHAR}*")

    # Match whole links first to keep public URLs and their paths readable. Quoting a
    # path delimits names with spaces. Bare single-component slash commands stay literal.
    tokens = re.compile(
        r"(?P<url>\b(?:https?|ssh|git|file)://(?:\[[^\]\n]+\]|[^\s<>\"'`\[\])])+)"
        rf"|(?P<remote>(?<![\w.@-])(?:[\w.+-]+@)?(?P<server>(?=[\w.-]{{2}}){_HOST_NAME}):(?!//)[~/]{_PATH_CHAR}*)"
        rf"|(?P<login>(?<![\w.@-])[\w.+-]+@(?P<host>{_HOST_NAME}))"
        rf"|(?P<ssh>\b(?:ssh|sftp)[ \t]+)(?P<ssh_host>{_HOST_NAME})(?=[\s;`]|$)"
        rf"|(?P<lan>{_LAN_NAME}|\b(?:desktop|laptop)-[a-z0-9]{{6,}}\b)|(?P<address>{_ADDRESS})"
        rf"|(?P<quote>[\"'`])(?P<quoted>{_ROOT}[^\n]*?)(?P=quote)"
        rf"|<(?P<angle>{_ROOT}[^>\n]+)>"
        rf"|(?P<path>(?:(?<![\w./\\-])|(?<=-I)|(?<=-L))(?:{'|'.join(local_paths)}))", re.I)

    hosts = {socket.gethostname().lower(), os.environ.get("COMPUTERNAME", "").lower()}
    hosts.update([host.split(".")[0] for host in hosts])
    hosts.discard("")

    def local_host(host):
        name = host.lower().rstrip(".")
        return (name in hosts or ("." not in name and ":" not in name)
                or name.endswith(_LAN_SUFFIXES) or _private_ip(name))

    def path_ref(raw, allow_command=False):
        for root in roots:
            path = type(root)(raw.replace("\\ ", " "))
            if path.is_relative_to(root):
                parts = path.relative_to(root).parts
                if ".." not in parts:
                    return "./" + "/".join(parts) if parts else "."
        if allow_command and re.fullmatch(r"/[\w-]+", raw):
            return raw
        return "[local path]"

    def replace(match):
        url = match["url"]
        if url:
            try:
                parsed = urlsplit(url)
                host = parsed.hostname or ""
            except ValueError:
                return "[local endpoint]"
            if parsed.scheme.lower() == "file":
                path = unquote(parsed.path)
                if re.match(r"^/[A-Za-z]:/", path):
                    path = path[1:]
                return path_ref(path) if host.lower() in ("", "localhost") else "[local path]"
            if local_host(host):
                return "[local endpoint]"
            return parsed._replace(netloc=parsed.netloc.rsplit("@", 1)[-1]).geturl() if "@" in parsed.netloc else url
        if match["remote"] or match["login"]:
            return "[local endpoint]" if local_host(match["server"] or match["host"]) else match[0]
        if match["ssh"]:
            return match["ssh"] + "[local endpoint]" if local_host(match["ssh_host"]) else match[0]
        if match["lan"]:
            return "[local host]"
        if match["address"]:
            return "[local address]" if _private_ip(match["address"]) else match[0]
        if match["quoted"]:
            return match["quote"] + path_ref(match["quoted"], allow_command=True) + match["quote"]
        if match["angle"]:
            return "<" + path_ref(match["angle"]) + ">"
        return path_ref(match["path"], allow_command=True)

    text = _ENV_ID.sub(r"\1[local identity]", text)
    text = tokens.sub(replace, text)
    for host in sorted(hosts, key=len, reverse=True):
        text = re.sub(r"(?<![\w.-])" + re.escape(host) + r"(?![\w-]|\.\w)", "[local host]", text, flags=re.I)
    identifiers = {state["id"], state.get("lead", {}).get("thread")}
    identifiers.update(worker.get("thread") for worker in state.get("workers", {}).values())
    for event in state.get("events", []):
        if event["kind"] == "subagent":
            children = (event.get("detail") or {}).get("receiver_thread_ids")
            if isinstance(children, list):
                identifiers.update(child for child in children if isinstance(child, str))
    for value in identifiers:
        if value and len(value) >= 8:
            text = text.replace(value, "[session]")
        elif value and value in text:
            text = re.sub(r"(?<![\w-])" + re.escape(value) + r"(?![\w-])", "[session]", text)
    return text
