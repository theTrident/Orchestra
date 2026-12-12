"""Compare the same checked assignment with a lead alone and two team sizes."""
import argparse
import json
from pathlib import Path
import sys
import tempfile
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from orchestra_core.backend import CLIBackend, Codex
from orchestra_core.demo import action, job, result
from orchestra_core.engine import Runner
from orchestra_core.store import Store
from orchestra_core.usage import usage_report


COUNTS = [17, 23, 11, 28, 7, 19]
GOAL = (f"Six boxes contain these card counts in order: {COUNTS}. Count all the cards. "
        "Use no tools or native subagents. If team_size is zero, calculate the sum yourself. "
        "Otherwise, split the list into equal consecutive groups. Assign one group per worker "
        "in a single dispatch. Each worker must return only its numeric subtotal in summary. "
        "Add their subtotals. Return only the numeric total in the finish message.")
# Check each partition independently of the scripted calculation.
EXPECTED = {0: [], 2: [51, 54], 3: [26, 39, 40]}


class Offline(Codex):
    """Run the JSONL adapter against this script without looking up a provider."""

    def __init__(self):
        CLIBackend.__init__(self, sys.executable)

    def _command(self, thread, context, path):
        return [self.executable, "-I", "-B", str(Path(__file__).resolve()), "--fixture"]


def fixture():
    ctx = json.loads(sys.stdin.read().split("Turn context (JSON)\n", 1)[1])
    if "worker" in ctx:
        subtotal = sum(json.loads(ctx["instruction"].removeprefix("Sum ")))
        reply = result(str(subtotal), ctx["instruction"])
    elif not ctx["team_size"]:
        reply = action("finish", str(sum(COUNTS)))
    elif not ctx["tasks"]:
        size = len(COUNTS) // ctx["team_size"]
        groups = [COUNTS[i:i+size] for i in range(0, len(COUNTS), size)]
        jobs = [job(f"counter{i}", f"Sum {group}") for i, group in enumerate(groups)]
        reply = action("delegate", "Count each group.", jobs)
    else:
        reply = action("finish", str(sum(int(t["result"]["summary"]) for t in ctx["tasks"])))
    print(json.dumps(dict(type="thread.started", thread_id="fixture-" + ctx.get("worker", "lead"))))
    print(json.dumps(dict(type="turn.started")))
    print(json.dumps(dict(type="item.completed", item=dict(type="agent_message", text=json.dumps(reply)))))
    print(json.dumps(dict(type="turn.completed")))


def measure(workers, live):
    with tempfile.TemporaryDirectory(prefix="orchestra-count-") as folder:
        workspace = Path(folder) / "work"
        workspace.mkdir()
        store = Store(Path(folder) / "records")
        run = store.create(GOAL, workspace, "codex", sandbox="read-only", team_size=workers)
        runner = Runner(store, backend=None if live else Offline())
        start = time.perf_counter()
        state = runner.drive(run)
        elapsed = time.perf_counter() - start
        if state["phase"] != "done" or state.get("acceptance_status") == "incomplete" or state["result"].strip() != "105":
            raise ValueError(f"Unexpected final result with {workers} workers")
        subtotals = sorted(int(t["result"]["summary"]) for t in state["tasks"]
                           if t["status"] == "done" and t["result"]["outcome"] == "done")
        if (subtotals != EXPECTED[workers] or len(state["tasks"]) != workers
                or any(e["kind"] == "subagent" for e in state["events"])):
            raise ValueError(f"Unexpected delegation or subtotals with {workers} workers")
        report = usage_report(store.read(run))
        return dict(mode="live" if live else "offline", workers=workers, cards=105,
                    elapsed_s=round(elapsed, 3), actors=report["actors"], **report["total"])


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--live", action="store_true", help="Use signed-in Codex sessions and consume provider usage")
    parser.add_argument("--workers", nargs="+", choices=tuple(EXPECTED), type=int, default=list(EXPECTED),
                        help="Select the comparison order. Zero runs the lead alone.")
    args = parser.parse_args()
    for workers in args.workers:
        print(json.dumps(measure(workers, args.live)), flush=True)


if __name__ == "__main__":
    if sys.argv[1:] == ["--fixture"]:
        fixture()
    else:
        main()
