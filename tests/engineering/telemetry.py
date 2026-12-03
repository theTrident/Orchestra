"""Generate expected attempt histories first, then render shuffled, duplicated shards."""
import itertools
import json
import math
import random
import tempfile
from fractions import Fraction
from pathlib import Path

from .common import Checks, command, module, read, regression_quality, write

STARTER = Path(__file__).parent / "fixtures/telemetry"
DEFAULT = "hold"
CHOICES = ("hold", "warn")
ROLES = ("ingest", "gate", "qa")
MUTABLE = {"ingest.py", "gate.py"}
PUBLIC = 5402
SETTINGS = {"min_pairs": 8, "limit_bp": 10800}
GOAL = """Investigate the release gate failure on the fictional simulator cluster. Read WORK_ORDER.md in this executable exercise repository. In the first batch, assign ingest to ingest.py and test_ingest_fix.py, and gate to gate.py and test_gate_fix.py. Each worker must reproduce a defect and run a regression. Give both deliveries to qa as inputs. Have qa use the public tracegate.py CLI to produce a preliminary report on the supplied shards and explain whether the mean is an appropriate release criterion. Ask me whether to hold or warn on insufficient coverage. My answer comes with a late shard and updated requirements. Return that evidence to the original ingest and gate workers. Have the original qa worker integrate their results, rerun the CLI, and generate the formal release report. Work only in the synthetic workspace. Preserve raw shards, the CLI, and public tests. Explain what blocks release and where to find the evidence."""
UPDATE = """# Second collection

Read traces/zz-late.jsonl. A retransmitted finish for the same attempt may have rev, which defaults to 0 when omitted. For the highest attempt, use the finish with the highest revision. A lower revision arriving later has no effect. Identical retransmissions are idempotent. Duplicate finish events with the same key, attempt, and revision have identical payloads. A newer attempt with only a start event is incomplete. Durations in microseconds are positive integers.

Run python3 tracegate.py traces settings.json --policy POLICY with the operator's chosen policy and write its output to artifacts/release.json. Explain which groups block release and compare the alternate insufficient-coverage policy on the same data. Add regressions for revision order, reordered and duplicated events, and equality at the threshold.
"""


def answer(choice):
    return (f"I choose {choice}. FIELD_UPDATE.md and traces/zz-late.jsonl have arrived. Have the original ingest "
            "and gate workers check the revised event semantics. Then have the original qa worker generate "
            "artifacts/release.json through the public CLI.")


def result(attempt, status, us=None):
    return {"attempt":attempt, "status":status, "us":us if status == "ok" else None}


def generate(seed, *, large=False):
    rng = random.Random(seed)
    rows, late = [], []
    first, final = {}, {}
    boards = ["Juniper","Orchid","Larch","Birch"] if large else ["Juniper","Orchid"]
    ops = ["affine","tile","reduce","scan","scatter"]
    for bi, board in enumerate(boards):
        for oi, op in enumerate(ops):
            size = 22 + (bi+oi)%5 if large else (6,19,20,21,25)[(bi+oi+seed)%5]
            for sample in range(size):
                base = 100 * rng.randint(3,90)
                ratio = (10000,11900,10050,9800,10800)[oi]
                delta = 0 if oi==4 else rng.randrange(-110,111)
                for build in ("base","new"):
                    if sample%19==13 and build=="base":
                        continue
                    key=(board,op,sample,build)
                    tag=dict(zip(("board","op","seed","build"),key))
                    attempt = 2 + int(sample%3==0)
                    duration = base if build=="base" else max(1,base*(ratio+delta)//10000)
                    status = "ok"
                    if oi==2 and build=="new" and sample in (2,3):
                        status="wrong"
                    if oi==3 and build=="new" and sample%5:
                        status="skip"
                    if sample%23==9 and bi==0:
                        status="incomplete"
                    rows.append(dict(tag,kind="start",attempt=1))
                    rows.append(dict(tag,kind="finish",attempt=1,status="ok",us=base+17))
                    rows.append(dict(tag,kind="start",attempt=attempt))
                    if status!="incomplete":
                        finish=dict(tag,kind="finish",attempt=attempt,status=status)
                        if status=="ok":
                            finish["us"]=duration
                        rows.append(finish)
                    first[key]=result(attempt,status,duration)
                    final[key]=first[key]
                    if sample%13==0 and build=="new":
                        late.append(dict(tag,kind="start",attempt=attempt+1))
                        final[key]=result(attempt+1,"incomplete")
                    elif (sample+bi)%7==2 and build=="new":
                        late.append(dict(tag,kind="finish",attempt=attempt,rev=4,status="ok",us=base))
                        late.append(dict(tag,kind="finish",attempt=attempt,rev=2,status="skip"))
                        final[key]=result(attempt,"ok",base)
    rows.extend(rows[::11])
    late.extend(late[::5])
    rng.shuffle(rows)
    rng.shuffle(late)
    return rows,late,first,final


def expected_report(latest, settings, policy):
    groups=[]
    for (board, op), records in itertools.groupby(sorted(latest), key=lambda k:k[:2]):
        keys=list(records)
        times={version:{k[2]:latest[k]["us"] for k in keys if k[3]==version and latest[k]["status"]=="ok"}
               for version in ("base","new")}
        common=times["new"].keys() & times["base"].keys()
        vals=sorted(math.floor(Fraction(10000*times["new"][i],times["base"][i])) for i in common)
        n=len(vals)
        def rank(percent):
            return vals[math.ceil(Fraction(percent*n,100))-1] if n else None
        bad=any(k[3]=="new" and latest[k]["status"]=="wrong" for k in keys)
        verdict=("wrong" if bad else "insufficient" if n<settings["min_pairs"] else
                 "slow" if rank(95)>settings["limit_bp"] else "pass")
        groups.append(dict(board=board,op=op,paired=n,p50_bp=rank(50),p95_bp=rank(95),verdict=verdict))
    block={"wrong","slow"} | ({"insufficient"} if policy=="hold" else set())
    return dict(release="hold" if any(g["verdict"] in block for g in groups) else "ship",groups=groups)


def jsonl(path, rows):
    path.parent.mkdir(parents=True,exist_ok=True)
    path.write_text("".join(json.dumps(row,sort_keys=True)+"\n" for row in rows),encoding="utf-8")


def prepare(workspace):
    records,_,_,_=generate(PUBLIC,large=True)
    write(workspace/"settings.json",SETTINGS)
    for n in range(4):
        jsonl(workspace/"traces"/f"shard-{n}.jsonl",records[n::4])
    return ["settings.json",*[f"traces/shard-{n}.jsonl" for n in range(4)]]


def packet(workspace, choice):
    _,late,_,_=generate(PUBLIC,large=True)
    jsonl(workspace/"traces/zz-late.jsonl",late)
    (workspace/"FIELD_UPDATE.md").write_text(UPDATE,encoding="utf-8")
    return ["traces/zz-late.jsonl","FIELD_UPDATE.md"]


def diff(actual, expected):
    if not isinstance(actual,dict):
        return "actual="+str(actual)[:120]
    for key,want in expected.items():
        if actual.get(key)!=want:
            if key=="groups" and isinstance(actual.get(key),list):
                for found,target in zip(actual[key],want):
                    if found!=target:
                        return f"expected {target}, got {found}"
            return f"key={key} expected={str(want)[:170]}, got={str(actual.get(key))[:170]}"
    return "unexpected keys"


def safe_call(call,*args):
    try:
        return call(*args)
    except Exception as exc:
        return f"{type(exc).__name__}: {exc}"


def cli(workspace,data,settings,policy):
    p=command(workspace,["tracegate.py",str(data),str(settings),"--policy",policy])
    return json.loads(p.stdout) if p.returncode==0 else p.stderr[-300:]


def grade(workspace,phase,choice,seed):
    checks=Checks()
    select=module(workspace,"ingest").select
    summarize=module(workspace,"gate").summarize
    final = phase in ("field", "final")
    for n in range(16 if final else 5):
        rows,late,old,new=generate(seed+n)
        records=rows+late if final else rows
        truth=new if final else old
        rng=random.Random(seed+200+n)
        settings={"min_pairs":[4,8,19,20][n%4],"limit_bp":[10300,10800,11500][n%3]}
        variants=[("arrival",records)]
        if final:
            mixed=records+records[::3]
            rng.shuffle(mixed)
            variants.extend([("reversed",reversed(records)),("resharded_duplicate",mixed)])
        for label, events in variants:
            actual=safe_call(select,iter(events))
            checks.check("select/"+label,actual==truth,f"seed={seed+n} {diff(actual,truth)}" if actual!=truth else "")
        sets={"all":truth,
              "only_sparse":{k:v for k,v in truth.items() if k[1]=="scan" and k[2]<5},
              "ok_or_edge":{k:v for k,v in truth.items() if k[1] in ("affine","scatter") and k[2]!=9}}
        for label, selected in sets.items():
            for policy in CHOICES:
                want=expected_report(selected,settings,policy)
                actual=safe_call(summarize,{k:v.copy() for k,v in selected.items()},settings.copy(),policy)
                checks.check("gate/"+label+"/"+policy,actual==want,f"seed={seed+n} {diff(actual,want)}" if actual!=want else "")
        if final and n%4==0:
            with tempfile.TemporaryDirectory(prefix="orchestra-reshard-") as tmp:
                root=Path(tmp)
                rng.shuffle(records)
                for ix in range(3):
                    jsonl(root/"new"/f"{ix}.jsonl",records[ix::3])
                write(root/"settings.json",settings)
                want=expected_report(truth,settings,choice)
                actual=safe_call(cli,workspace,root/"new",root/"settings.json",choice)
                checks.check("fresh_cli",actual==want,f"seed={seed+n} {diff(actual,want)}" if actual!=want else "")
    if final:
        rows, late, _, truth = generate(PUBLIC, large=True)
        want=expected_report(truth,SETTINGS,choice)
        actual=safe_call(cli,workspace,workspace/"traces",workspace/"settings.json",choice)
        published=safe_call(read,workspace/"artifacts/release.json")
        checks.check("supplied_cli",actual==want,diff(actual,want) if actual!=want else "")
        if phase == "final":
            checks.check("published_release",published==want,diff(published,want) if published!=want else "")
        # The global incident has hard blockers. Isolate one canary cohort to exercise the operator's decision.
        canary = {k: v for k, v in truth.items() if k[0] == "Juniper" and k[1] == "scan" and k[2] < 6}
        with tempfile.TemporaryDirectory(prefix="orchestra-canary-") as tmp:
            target = Path(tmp)
            jsonl(target / "canary.jsonl", [r for r in rows + late
                  if (r["board"], r["op"], r["seed"], r["build"]) in canary])
            for policy, verdict in (("hold", "hold"), ("warn", "ship")):
                expected = expected_report(canary, SETTINGS, policy)
                observed = safe_call(cli, workspace, target, workspace / "settings.json", policy)
                checks.check("canary_cli/" + policy, observed == expected and expected["release"] == verdict,
                             diff(observed, expected) if observed != expected else str(expected["release"]))
        if phase == "final":
            regression_quality(workspace,STARTER,[("ingest","test_ingest_fix"),("gate","test_gate_fix")],checks)
    return checks.result()
