"""Compare one worker's time to deliver identical, independently checked regression evidence."""
import argparse
import json
import random
import re
import shutil
import subprocess
import sys
import tempfile
import time
from collections import Counter
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from engineering.common import prepare_output_directory
from fixtures.workflow_shard import receipt
from orchestra_core.backend import Codex
from orchestra_core.demo import action, job, result
from orchestra_core.engine import Runner
from orchestra_core.store import Store

CASES = {"short": (2, 2), "balanced": (48, 48), "long-tail": (80, 4), "busy-source": (4, 80)}
COMMANDS = {"solo": "serial", "local-parallel": "parallel", "independent": "serial", "handoff": "left",
            "peer": "left", "delivery": "left"}
RECEIPT = re.compile(r"^(?:left|right):\d+:[0-9a-f]{16}$", re.M)
GOAL = ("Deliver the left and right regression receipts. Each worker must work without native subagents. "
        "Only run the exact requested command in this fictional checkout. Use no extra checkpoints or tools. "
        "Copy each receipt unchanged into its own evidence string. Do not repeat a finished command.")


def prepare(work, sizes, seed):
    work.mkdir(parents=True)
    shutil.copytree(ROOT / "orchestra_core", work / "orchestra_core", ignore=shutil.ignore_patterns("__pycache__"))
    shutil.copyfile(ROOT / "tests/test_virtual.py", work / "test_virtual.py")
    shutil.copyfile(ROOT / "tests/fixtures/workflow_shard.py", work / "shard.py")
    rng = random.Random(seed)
    picks = rng.sample(range(256), sum(sizes))
    spec = {"challenge": f"{rng.getrandbits(64):016x}", "left": picks[:sizes[0]], "right": picks[sizes[0]:]}
    (work / "shards.json").write_text(json.dumps(spec))
    return {side: receipt(side, spec["challenge"], spec[side]) for side in ("left", "right")}


class Trial:
    def __init__(self, mode, live):
        self.mode = mode
        self.live = live
        self.events = []
        self.turns = []
        self.commands = []
        self.provider = None
        check = f"Run python3 -B shard.py {COMMANDS[mode]}."
        if mode == "peer":
            check += (" In the first turn return ask_peer to source for its right receipt and put your left receipt in evidence. "
                      "When peer_replies arrives, return done with both receipts from your checkpoint and the reply.")
        elif mode == "delivery":
            check += (" Save your left receipt in evidence and return use_delivery with peer=source. "
                      "When its delivery arrives in inputs, return done with both receipts.")
        elif mode == "handoff":
            check += " Return done with your left receipt and the right receipt from inputs."
        else:
            check += " Return done with both receipts from that command."
        self.jobs = [job("audit", check, *(["@source"] if mode == "handoff" else []))]
        if mode in ("independent", "handoff", "peer", "delivery"):
            self.jobs.append(job("source", "Run python3 -B shard.py right and return done with its receipt. "
                                 "For a peer_request, copy the right receipt from your own delivery without rerunning it."))

    def attach(self, driver_fd):
        if self.live:
            self.provider = Codex(driver_fd)
        return self

    def cancel(self):
        if self.provider:
            self.provider.cancel()

    def report(self, event):
        self.events.append((event["kind"], event.get("actor"), time.perf_counter()))

    def scripted(self, ctx, notify):
        name = ctx["worker"]
        notify("thread", "fixture-" + name)
        if "peer_request" in ctx:
            return ctx["peer_request"]["own_delivery"]
        if ctx["peer_replies"]:
            evidence = ctx["checkpoint"]["evidence"] + ctx["peer_replies"][0]["result"]["evidence"]
            return result("Both shards verified", *evidence)
        if self.mode == "delivery" and ctx["checkpoint"] and ctx["inputs"]:
            evidence = ctx["checkpoint"]["evidence"] + ctx["inputs"][0]["result"]["evidence"]
            return result("Both shards verified", *evidence)
        command = "right" if name == "source" else COMMANDS[self.mode]
        argv = [sys.executable, "-B", "shard.py", command]
        output = subprocess.check_output(argv, cwd=ctx["workspace"], text=True, timeout=300)
        notify("activity", f"Exit 0  shard.py {command}\n{output}")
        evidence = output.splitlines()
        if name == "audit" and self.mode in ("peer", "delivery"):
            outcome = "ask_peer" if self.mode == "peer" else "use_delivery"
            return dict(outcome=outcome, peer="source", summary="The audit needs the right receipt", evidence=evidence)
        if ctx["inputs"]:
            evidence += ctx["inputs"][0]["result"]["evidence"]
        return result("Shard verification complete", *evidence)

    def turn(self, role, thread, ctx, notify):
        if role == "lead":
            notify("thread", "fixed-plan")
            return action("finish", "Evidence collected") if ctx["tasks"] else action("delegate", "Dispatch shards", self.jobs)
        name = ctx["worker"]
        if len(self.turns) >= 10:
            raise RuntimeError("The worker exceeded the benchmark turn limit")

        def observed(kind, value):
            if kind == "activity" and value.startswith("Exit 0 "):
                self.commands.extend((name, item) for item in RECEIPT.findall(value.partition("\n")[2]))
            notify(kind, value)

        start = time.perf_counter()
        try:
            if self.provider:
                return self.provider.turn(role, thread, ctx, observed)
            return self.scripted(ctx, observed)
        finally:
            self.turns.append((name, time.perf_counter() - start))

    def measure(self, location, expected):
        store = Store(location / "records")
        run_id = store.create(GOAL, location / "work", "codex", "workspace-write", len(self.jobs))
        start = time.perf_counter()
        # Keep the production lock, scheduler, worker adapter and session resumption. Hold lead planning constant.
        with patch("orchestra_core.engine.Codex", self.attach):
            state = Runner(store, self.report).drive(run_id)
        complete = time.perf_counter()
        audit = next(t for t in state["tasks"] if t["worker"] == "audit")
        if state["phase"] != "done" or audit["result"]["outcome"] != "done" or sorted(audit["result"]["evidence"]) != sorted(expected.values()):
            raise ValueError("The audit did not deliver the two expected receipts")
        wanted = [("audit", expected["left"])]
        if self.mode in ("solo", "local-parallel", "independent"):
            wanted.append(("audit", expected["right"]))
        if len(self.jobs) == 2:
            wanted.append(("source", expected["right"]))
            source = next(t for t in state["tasks"] if t["worker"] == "source")
            if source["result"]["evidence"] != [expected["right"]]:
                raise ValueError("The source receipt was not delivered")
        if Counter(self.commands) != Counter(wanted):
            raise ValueError(f"Unexpected executed shard receipts: {self.commands}")
        kinds = [e[0] for e in self.events]
        if ("subagent" in kinds or kinds.count("peer_reply") != int(self.mode == "peer")
                or kinds.count("use_delivery") != int(self.mode == "delivery")
                or len({a["thread"] for a in state["workers"].values()}) != len(self.jobs)):
            raise ValueError("Unexpected collaboration or session use")
        if self.mode in ("peer", "delivery"):
            expected_turns = {"audit": 2, "source": 2 if self.mode == "peer" else 1}
            if Counter(name for name, _ in self.turns) != expected_turns:
                raise ValueError("Unexpected number of worker turns for the handoff")

        def stamp(kind, actor=None):
            return next(t for k, a, t in self.events if k == kind and (actor is None or actor == a))

        dispatch, first, delivery = stamp("delegate"), stamp("work", "audit"), stamp("delivered", "audit")
        audit_turns = [d for name, d in self.turns if name == "audit"]
        return dict(run=run_id, target_s=round(delivery-dispatch, 3), after_start_s=round(delivery-first, 3),
                    target_active_s=round(sum(audit_turns), 3), team_s=round(complete-start, 3),
                    target_turns=len(audit_turns), worker_turns=len(self.turns), shard_executions=len(self.commands),
                    peer_wait_s=round(stamp("peer_reply")-stamp("peer_ask"), 3) if self.mode == "peer" else 0)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live", action="store_true", help="Use signed-in Codex workers; the default uses scripted workers with real tests")
    parser.add_argument("--cases", nargs="+", choices=CASES, default=list(CASES))
    parser.add_argument("--modes", nargs="+", choices=COMMANDS, default=list(COMMANDS))
    parser.add_argument("--repeats", type=int, default=2, help="Paired repetitions with fresh workspaces and sessions")
    parser.add_argument("--seed", type=int, default=4187)
    parser.add_argument("--out", type=Path, help="New results directory (defaults to a temporary directory)")
    args = parser.parse_args()
    if args.repeats < 1 or any(len(items) != len(set(items)) for items in (args.cases, args.modes)):
        parser.error("Use a positive repetition count and distinct modes and cases")
    folder = (args.out or Path(tempfile.mkdtemp(prefix="orchestra-benchmark-"))).resolve()
    prepare_output_directory(folder, temporary=args.out is None)
    print("Results", folder, flush=True)
    failed = 0
    with (folder / "samples.jsonl").open("x") as log:
        for rep in range(args.repeats):
            for case in args.cases:
                index = list(CASES).index(case)
                seed = random.Random(f"{args.seed}/{case}/{rep}").randrange(2**31)
                modes = args.modes if (rep + index) % 2 == 0 else list(reversed(args.modes))
                for mode in modes:
                    row = dict(backend="codex" if args.live else "scripted", case=case, pair=rep+1, seed=seed, mode=mode)
                    dest = folder / f"{case}-{rep+1}-{mode}"
                    expected = prepare(dest / "work", CASES[case], seed)
                    try:
                        row.update(Trial(mode, args.live).measure(dest, expected), valid=True)
                    except (RuntimeError, ValueError, OSError, subprocess.SubprocessError, StopIteration) as exc:
                        failed += 1
                        row.update(valid=False, error=str(exc))
                    print(json.dumps(row), file=log, flush=True)
                    print(case, rep+1, mode, row.get("target_s", row.get("error")), flush=True)
    return int(bool(failed))


if __name__ == "__main__":
    raise SystemExit(main())

