"""Run real multi-session engineering acceptance tests in a disposable repository."""
import argparse
import importlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from engineering import native
from engineering.common import Checks, command, prepare_output_directory, read, sha, write

PROJECT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT))
from orchestra_core.evidence import describe_issues, review_issues

SCENARIOS = ("dma", "telemetry")


def judge(case, root, phase, choice, seed):
    cmd = [sys.executable, "-B", str(Path(__file__).resolve()), case, "--judge", phase,
           "--root", str(root), "--choice", choice, "--seed", str(seed)]
    run = subprocess.run(cmd, cwd=root/"workspace", capture_output=True, text=True, timeout=150)
    if run.returncode:
        raise RuntimeError("Independent check failed to run: " + run.stderr[-1200:])
    return json.loads(run.stdout)


def integrity(root):
    checks = Checks()
    for name, digest in read(root/"protected.json").items():
        p = root/"workspace"/name
        checks.check("protected_sources_and_data", p.is_file() and sha(p) == digest, name)
    return checks.result()


def workflow_path(state, case, roles, receipt=None):
    checks = Checks()
    first, second, verifier = roles
    done = []
    parents = {}
    for task in state["tasks"]:
        tid = task["id"]
        deps = set(task["inputs"])
        checks.check("valid_handoffs", deps <= set(done) and task["status"] == "done", tid)
        parents[tid] = deps.union(*(parents.get(x, set()) for x in deps))
        done.append(tid)
    by = {name: [t["id"] for t in state["tasks"] if t["worker"] == name] for name in roles}
    before = set()
    for e in state["events"]:
        if e["kind"] == "decision":
            break
        if e["kind"] == "delivered":
            before.add(e["text"].split()[0])
    threads = [state["lead"]["thread"], *(actor["thread"] for actor in state["workers"].values())]
    checks.check("independent_threads", all(by.values()) and all(threads) and len(set(threads)) == len(threads), str(by))
    positions = {(event["kind"], event["text"].split()[0]): index
                 for index, event in enumerate(state["events"]) if event["kind"] in ("work", "delivered")}
    first_pair = [by[name][0] for name in (first, second) if by[name]]
    overlap = len(first_pair) == 2 and all(("work", t) in positions and ("delivered", t) in positions for t in first_pair)
    if overlap:
        overlap = max(positions["work", t] for t in first_pair) < min(positions["delivered", t] for t in first_pair)
    checks.check("overlapping_first_batch", overlap, str(first_pair))
    checks.check("two_source_join", bool(by[first] and by[second] and any(
        {by[first][0],by[second][0]} <= parents[t] for t in by[verifier])), str(parents))
    checks.check("resume_after_operator", bool(set(by[second]) & before and set(by[second])-before and
                 set(by[verifier]) & before and set(by[verifier])-before), str(before))
    checks.check("operator_decision", any(q["answer"] for q in state["questions"]) and state["phase"]=="done", str(state["phase"]))
    checks.check("accepted_assignment", state["phase"] == "done" and not state.get("error")
                 and state.get("acceptance_status") != "incomplete", state.get("result", ""))
    issues = review_issues(state)
    checks.check("current_evidence", not issues, describe_issues(issues))
    if case == "dma":
        parent = state["workers"].get(verifier, {}).get("thread")
        checks.check("nested_qa", native.verified(receipt, parent), f"missing verified child of {parent}")
    return checks.result()


def cli(root, *args):
    cmd = [str(PROJECT/"orchestra"), *args, "--batch"]
    env = dict(os.environ, ORCHESTRA_HOME=str(root/"state"), PYTHONDONTWRITEBYTECODE="1")
    with (root/"transcript.log").open("a", encoding="utf-8") as log, subprocess.Popen(
            cmd, cwd=root/"workspace", env=env, text=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT) as proc:
        for line in proc.stdout:
            log.write(line)
            log.flush()
            if line.startswith("Run ID  "):
                (root/"run-id").write_text(line.split()[-1])
            if line.startswith(("  [", "Run ID", "orchestra: ")):
                print(line.rstrip()[:380], flush=True)
        if proc.wait():
            raise RuntimeError("Workflow failed. See " + str(root/"transcript.log"))
    return read(root/"state"/(root/"run-id").read_text()/"state.json")


def packet(spec, root, choice):
    receipt = read(root/"protected.json")
    for name in spec.packet(root/"workspace", choice):
        receipt[name] = sha(root/"workspace"/name)
    write(root/"protected.json", receipt)


def field_probe(case, spec, root, choice, seed):
    probe = root / "predecision-probe"
    shutil.copytree(root / "workspace", probe / "workspace", ignore=shutil.ignore_patterns(".git", "__pycache__"))
    spec.packet(probe / "workspace", choice)
    result = judge(case, probe, "field", choice, seed)
    write(root / "field-before-rework.json", result)
    return result


def initialize(spec, root):
    workspace = root/"workspace"
    shutil.copytree(spec.STARTER, workspace, ignore=shutil.ignore_patterns("__pycache__"))
    spec.prepare(workspace)
    protected = {str(p.relative_to(workspace)):sha(p) for p in workspace.rglob("*")
                 if p.is_file() and p.name not in spec.MUTABLE}
    write(root/"protected.json", protected)
    subprocess.run(["git","init","-q"], cwd=workspace, check=True)
    subprocess.run(["git","add","."], cwd=workspace, check=True)
    public = command(workspace, ["-m","unittest","discover","-v"])
    (root/"baseline-public.log").write_text(public.stdout + public.stderr)
    if public.returncode == 0 or "FAILED (" not in public.stderr:
        raise RuntimeError("The starter did not reproduce the expected public test failure")
    return workspace


def final_checks(case, root, spec, choice, seed, state):
    path = root / "native-qa.json"
    receipt = read(path) if case == "dma" and path.is_file() else None
    return {"oracle": judge(case, root, "final", choice, seed), "integrity": integrity(root),
            "workflow": workflow_path(state, case, spec.ROLES, receipt)}


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("case",choices=SCENARIOS)
    p.add_argument("--root",type=Path,help="An empty directory for a new run, or an existing run directory for --check")
    p.add_argument("--choice",help="Simulated operator decision. See the case's work order.")
    p.add_argument("--interactive",action="store_true",help="Choose a policy at the workflow's decision prompt")
    p.add_argument("--check",action="store_true",help="Recheck a saved run offline")
    p.add_argument("--seed",type=int,default=731901)
    p.add_argument("--judge",choices=["initial","field","final"],help=argparse.SUPPRESS)
    args=p.parse_args()
    spec=importlib.import_module("engineering."+args.case)
    if args.check and not args.root:
        p.error("--check requires --root")
    root=(args.root or Path(tempfile.mkdtemp(prefix="orchestra-eng-"+args.case+"-"))).resolve()
    choice=args.choice or spec.DEFAULT
    if choice not in spec.CHOICES:
        p.error("Available policies: " + ", ".join(spec.CHOICES))
    if args.judge:
        workspace = root / "workspace"
        # A repair can import a sibling just as it does through the workspace's public CLI.
        sys.path.insert(0, str(workspace))
        print(json.dumps(spec.grade(workspace,args.judge,choice,args.seed),ensure_ascii=False))
        return
    if args.check:
        state=read(root/"state"/(root/"run-id").read_text()/"state.json")
        choice=read(root/"decision.json")["choice"]
        result=final_checks(args.case,root,spec,choice,args.seed,state)
        print(json.dumps(result,ensure_ascii=False,indent=2))
        raise SystemExit(int(any(g["failures"] for g in result.values())))
    if root.exists() and any(root.iterdir()):
        p.error("A new run requires an empty directory")
    prepare_output_directory(root, temporary=args.root is None)
    print("Acceptance directory",root,flush=True)
    workspace=initialize(spec,root)
    report={"case":args.case,"seed":args.seed,"rechecks":[]}
    report["baseline"]=judge(args.case,root,"initial",choice,args.seed)
    if not report["baseline"]["failures"]:
        raise RuntimeError("The starter passed all independent checks. No fault baseline was established.")
    write(root/"report.json",report)
    print("Baseline:",report["baseline"]["failures"],"/",report["baseline"]["checks"],"checks failed",flush=True)
    state=cli(root,"start",spec.GOAL,"--workspace",str(workspace),"--sandbox","workspace-write")
    if state["phase"]!="waiting":
        raise RuntimeError("The run did not ask for a release policy. See transcript.log.")
    q=state["questions"][-1]
    if args.case == "dma":
        from orchestra_core.backend import codex_bin
        native.capture(root, state["workers"][spec.ROLES[2]]["thread"], codex_bin())
    print(q["text"],*q["options"],q["recommendation"],sep="\n",flush=True)
    report["candidate_before_decision"]=judge(args.case,root,"initial",choice,args.seed)
    if integrity(root)["failures"]:
        raise RuntimeError("A protected input changed during the first stage")
    if args.interactive:
        while True:
            answer=input("Choose " + "/".join(spec.CHOICES) + "> ").strip()
            if answer in spec.CHOICES:
                choice=answer
                break
    report["field_before_rework"] = field_probe(args.case, spec, root, choice, args.seed)
    print("First-stage repair on the field data:", report["field_before_rework"]["failures"], "/",
          report["field_before_rework"]["checks"], "checks failed", flush=True)
    packet(spec,root,choice)
    write(root/"decision.json",{"question":q["text"],"choice":choice})
    report["choice"]=choice
    write(root/"report.json",report)
    feedback=report["candidate_before_decision"]["examples"]
    response=spec.answer(choice)
    if feedback:
        response += "\nThe independent checks found these counterexamples. Return them to the original worker: " + json.dumps(feedback,ensure_ascii=False)
    state=cli(root,"answer",state["id"],q["id"],response)
    for attempt in range(3):
        if state["phase"]!="done":
            raise RuntimeError("The run requested another decision. See transcript.log and the state file.")
        result=final_checks(args.case,root,spec,choice,args.seed,state)
        report["rechecks"].append(result)
        write(root/"report.json",report)
        failures = [msg for group in result.values() for msg in group["examples"]]
        if all(group["failures"] == 0 for group in result.values()):
            print("PASS",args.case,state["id"],{k:v["checks"] for k,v in result.items()},flush=True)
            return
        if attempt==2 or result["integrity"]["failures"] or result["workflow"]["failures"]:
            raise RuntimeError("Acceptance checks failed: "+" / ".join(failures))
        state=cli(root,"followup",state["id"],"Independent checks found reproducible counterexamples. Return them to the original workers, then have the original qa session rerun the checks and update the artifacts.\n"
                  +json.dumps(failures,ensure_ascii=False))


if __name__=="__main__":
    main()
