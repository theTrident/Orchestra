"""Collect an independent, portable receipt for a real Codex parent/child relationship."""
import json
import subprocess
import threading

from .common import write


def collect(executable, parent):
    process = subprocess.Popen([executable, "app-server", "--stdio"], text=True, stdin=subprocess.PIPE,
                               stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    timer = threading.Timer(25, process.kill)
    timer.start()
    request_id = 0

    def send(message):
        process.stdin.write(json.dumps(message) + "\n")
        process.stdin.flush()

    def request(method, params):
        nonlocal request_id
        request_id += 1
        send({"method": method, "id": request_id, "params": params})
        for line in process.stdout:
            response = json.loads(line)
            if response.get("id") == request_id:
                if "error" in response:
                    raise RuntimeError(f"Codex {method}: {response['error']}")
                return response["result"]
        raise RuntimeError(f"Codex closed before replying to {method}")

    try:
        request("initialize", {"clientInfo": {"name": "orchestra-acceptance", "version": "1"},
                               "capabilities": {"experimentalApi": True}})
        send({"method": "initialized"})
        children = {}
        for archived in (False, True):
            params = {"parentThreadId": parent, "sourceKinds": ["subAgentThreadSpawn"], "limit": 100,
                      "archived": archived}
            while True:
                page = request("thread/list", params)
                for record in page["data"]:
                    source = record.get("source", {})
                    spawn = source.get("subAgent", {}).get("thread_spawn", {}) if isinstance(source, dict) else {}
                    if spawn.get("parent_thread_id") == parent and record["id"] != parent:
                        children[record["id"]] = {"id": record["id"], "parent": parent,
                                                  "path": spawn.get("agent_path"), "depth": spawn.get("depth")}
                if not page.get("nextCursor"):
                    break
                params["cursor"] = page["nextCursor"]
        return {"method": "thread/list", "parent": parent, "children": list(children.values())}
    finally:
        timer.cancel()
        if process.poll() is None:
            process.terminate()
        try:
            process.wait(timeout=3)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()
        process.stdin.close()
        process.stdout.close()


def capture(root, parent, executable):
    receipt = collect(executable, parent)
    write(root / "native-qa.json", receipt)
    return receipt


def verified(receipt, parent):
    return bool(parent and receipt and receipt.get("method") == "thread/list" and receipt.get("parent") == parent
                and any(child.get("parent") == parent and child.get("id") and child["id"] != parent
                        for child in receipt.get("children", [])))
