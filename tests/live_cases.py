"""Opt-in real Codex scenarios. All prompts and operator decisions are fictional."""
import argparse
import json
import re
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from orchestra_core.cli import report
from orchestra_core.engine import Runner
from orchestra_core.store import Store

CASES = {
    "cards": (
        "Use only these fictional paper-card quotes. Dispatch blue and gold in parallel. Blue costs 7 yuan "
        "for 10 cards per pack. Have blue price three packs and call a native subagent to check both totals, "
        "waiting for its response. Gold costs 9 yuan for 15 cards per pack. Have gold price three packs. "
        "Give both results as inputs to compare to calculate the difference. Ask whether budget or card count "
        "matters more. Return the decision to the same compare worker and report the result.",
        ["Prioritize card count and choose gold."]),
    "inventory": (
        "Use only the fictional inventory data in this prompt. Dispatch intake and audit in parallel. "
        "Intake starts with 24 units, receives 9, and records shipments of 4, 4, and 3. Audit finds that the "
        "first two shipments share ticket X7 and count only once. Return audit's evidence as inputs to the "
        "original intake worker to correct the draft. Have checker verify it independently. Ask two successive "
        "questions: whether to report units or full boxes of five plus a remainder, then whether to show the "
        "calculation or just the totals. Return both answers to the same checker and finish. Use digits for counts.",
        ["Report full boxes of five and the remaining units.", "Include the calculation."]),
    "weights": (
        "Use only this fictional carton specification. Individual weights are 2, 3, and 5 grams and quantities "
        "are 4, 6, and 8. Anything above 65 grams is overweight. You may make that decision directly. Assign "
        "weigh to call two native subagents in parallel for independent checks by category sum and baseline "
        "weight. Wait for both results and include both calculations and the visible subagent IDs in the evidence. "
        "Have the lead report the decision.",
        []),
}


def check(state, name):
    if state["phase"] != "done" or state["error"] or state.get("acceptance_status") == "incomplete":
        raise AssertionError(f"Run did not pass: {state['phase']}, {state['error'] or state.get('result')}")
    tasks = state["tasks"]
    workers = state["workers"]
    assert all(t["status"] == "done" for t in tasks)
    assert len({state["lead"]["thread"], *(v["thread"] for v in workers.values())}) == 1 + len(workers)
    assert all(q["answer"] for q in state["questions"])
    assert len(state["questions"]) == len(CASES[name][1])
    seen = set()
    for task in tasks:
        assert set(task["inputs"]) <= seen
        seen.add(task["id"])
    def jobs(actor):
        return [t for t in tasks if t["worker"] == actor]
    def subevents(actor):
        return [e for e in state["events"] if e["kind"] == "subagent" and e["actor"] == actor]
    answer = state["result"].casefold()
    if name == "cards":
        assert {"blue","gold","compare"} <= set(workers)
        compare = jobs("compare")
        assert len(compare) >= 2 and {jobs("blue")[0]["id"],jobs("gold")[0]["id"]} <= set(compare[0]["inputs"])
        assert subevents("blue") and all(word in answer for word in ("gold","27","45"))
    elif name == "inventory":
        assert len(jobs("intake")) >= 2 and len(jobs("checker")) >= 2
        assert jobs("audit")[0]["id"] in jobs("intake")[1]["inputs"]
        assert "26" in answer and re.search(r"\b5\s+(?:full\s+)?(?:boxes|cartons)\b", answer) and re.search(r"\b1\s+(?:(?:loose|remaining|leftover)\s+)?(?:units?|items?|pieces?)\b", answer)
    else:
        assert jobs("weigh") and subevents("weigh")
        assert "66" in answer and "overweight" in answer
        assert len(jobs("weigh")[0]["result"]["evidence"]) >= 2


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("case", choices=[*CASES, "all"])
    parser.add_argument("--check", metavar="RUN_ID", help="Recheck a live run in ORCHESTRA_HOME")
    args = parser.parse_args()
    if args.check:
        if args.case == "all":
            parser.error("--check requires one case name")
        check(Store().read(args.check), args.case)
        print(f"PASS {args.case} {args.check}")
        return
    root = Path(tempfile.mkdtemp(prefix="orchestra-live-"))
    workspace = root/"workspace"
    workspace.mkdir()
    store = Store(root/"state")
    print(f"Scenario directory {root}", flush=True)
    for name in CASES if args.case == "all" else [args.case]:
        goal, answers = CASES[name]
        run = store.create(goal, workspace, "codex", "read-only")
        print(f"{name} {run}", flush=True)
        state = Runner(store, report).drive(run)
        for choice in answers:
            assert state["phase"] == "waiting", json.dumps(state["result"], ensure_ascii=False)
            state = Runner(store, report).drive(run, answer=(state["questions"][-1]["id"], choice))
        check(state, name)
        print(f"PASS {name} {run}", flush=True)


if __name__ == "__main__":
    main()
