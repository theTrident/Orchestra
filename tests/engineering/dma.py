"""Independent dense-copy reference and seeded transfer-stream checks."""
import copy
import json
import random
from pathlib import Path

from .common import Checks, command, module, read, regression_quality, write

STARTER = Path(__file__).parent / "fixtures/dma"
DEFAULT = "compat"
CHOICES = ("compat", "strict")
ROLES = ("planner", "replay", "qa")
MUTABLE = {"planner.py", "replay.py"}
GOAL = """Fix the regression on the fictional Mosaic board in the current workspace. Read WORK_ORDER.md. In the first batch, assign planner to planner.py and test_planner_fix.py, and replay to replay.py and test_replay_fix.py. Each worker must reproduce a failure, fix its module, and add a regression. Give both deliveries to qa as inputs. Have qa test the JSON CLI and call a native subagent for an independent coverage review. The development workers own the modules. Once the first stage has evidence, ask me to choose compat or strict for legacy firmware. My answer will arrive with new field evidence. Return the evidence to the original replay worker, then have the original qa worker generate the required artifact and rerun the public suite. Work only with the synthetic material in this directory. Report the root causes, fixes, commands, and evidence."""
PACKET = """# Second board capture

The field capture uses overlapping views of one bytearray. Read every valid source byte as it was at the start of the call. Preserve destination padding and all bytes outside the destination view. Records can arrive out of order. The transfer must cover every legal (row, col) exactly once. The src, dst, lanes, and valid fields must match the specification for that position. All valid source and destination bytes must fit in the buffer.

Current records include valid. In compat mode, infer a missing length from the remaining bytes in the logical row. In strict mode, reject the entire batch if any record omits valid. Support both policies. Raise ValueError for an incorrect address, duplicate or missing block, incorrect width, or out-of-bounds access. If the last record is invalid, every byte in the buffer must still be intact.

capture.json is a synthetic request in the field format with the selected policy. Run python3 tilecopy.py with the capture on standard input and save the output to artifacts/capture-output.json. Add regressions for overlap, legacy records, and atomic rejection of invalid batches.
"""


def prepare(workspace):
    return []


def answer(choice):
    return (f"I choose {choice}. Read the new FIELD_UPDATE.md and capture.json. Return the previous QA evidence "
            "to the original replay worker. Have the original qa worker use the public CLI to generate artifacts/capture-output.json.")


def new_spec(rng, i, overlap):
    rows, cols = rng.randrange(1, 7), rng.randrange(1, 19)
    if i % 17 == 0:
        rows = 0
    elif i % 23 == 0:
        cols = 0
    lanes = rng.choice([1, 2, 4, 8])
    src_stride, dst_stride = cols + rng.randrange(9), cols + rng.randrange(9)
    src = 12 + rng.randrange(8)
    dests = [src + rows * src_stride + 13, src + 1, src - 1, src, src + src_stride]
    dst = dests[i % len(dests)] if overlap else dests[0]
    return dict(rows=rows, cols=cols, lanes=lanes, src_base=src, dst_base=dst,
                src_stride=src_stride, dst_stride=dst_stride)


def descriptors(s):
    out = []
    for r in range(s["rows"]):
        src_row = range(s["src_base"] + r*s["src_stride"], s["src_base"] + r*s["src_stride"] + s["cols"])
        dst_row = range(s["dst_base"] + r*s["dst_stride"], s["dst_base"] + r*s["dst_stride"] + s["cols"])
        for col in range(0, s["cols"], s["lanes"]):
            chunk = src_row[col:col+s["lanes"]]
            out.append(dict(row=r, col=col, src=chunk[0], dst=dst_row[col], lanes=s["lanes"], valid=len(chunk)))
    return out


def reference(image, s):
    output = bytearray(image)
    for r in range(s["rows"]):
        src = s["src_base"] + r*s["src_stride"]
        dst = s["dst_base"] + r*s["dst_stride"]
        output[dst:dst+s["cols"]] = image[src:src+s["cols"]]
    return bytes(output)


def packet(workspace, choice):
    spec = dict(rows=3,cols=7,lanes=4,src_base=7,dst_base=8,src_stride=9,dst_stride=10)
    records = descriptors(spec)[::-1]
    for item in records[::2]:
        del item["valid"]
    data = dict(spec=spec, records=records, memory=bytes(range(64)).hex(), policy=choice)
    (workspace/"FIELD_UPDATE.md").write_text(PACKET, encoding="utf-8")
    write(workspace/"capture.json", data)
    return ["FIELD_UPDATE.md", "capture.json"]


def run_stream(apply, image, spec, records, policy):
    memory = bytearray(image)
    try:
        apply(memory, spec, copy.deepcopy(records), policy=policy)
        return ("ok", bytes(memory))
    except ValueError:
        return ("reject", bytes(memory))
    except Exception as exc:
        return (type(exc).__name__, bytes(memory))


def grade(workspace, phase, choice, seed):
    checks = Checks()
    build = module(workspace, "planner").build
    apply = module(workspace, "replay").apply
    rng = random.Random(seed)
    final = phase in ("field", "final")
    for i in range(180 if final else 35):
        spec = new_spec(rng, i, final)
        image = rng.randbytes(24 + max(spec["src_base"] + spec["rows"]*spec["src_stride"],
                                       spec["dst_base"] + spec["rows"]*spec["dst_stride"]))
        wanted = reference(image, spec)
        stream = descriptors(spec)
        try:
            plan_ok = build(spec.copy()) == stream
        except Exception:
            plan_ok = False
        checks.check("descriptor_layout", plan_ok, f"seed={seed} case={i} spec={spec}")
        if final:
            rng.shuffle(stream)
        checks.check("whole_memory_v2", run_stream(apply,image,spec,stream,"compat") == ("ok",wanted),
                     f"case={i} base=({spec['src_base']},{spec['dst_base']}) cols={spec['cols']}")
        if not final:
            continue
        checks.check("whole_memory_strict_v2", run_stream(apply, image, spec, stream, "strict") == ("ok", wanted),
                     f"case={i} strict mode must also accept current-format streams")
        if not stream:
            continue
        legacy = copy.deepcopy(stream)
        for desc in legacy[::2]:
            del desc["valid"]
        for policy, expected in (("strict",("reject",image)), ("compat",("ok",wanted))):
            checks.check("archive_"+policy, run_stream(apply,image,spec,legacy,policy) == expected, f"case={i}")
        for field, value in (("src", stream[-1]["src"] + 1), ("dst", stream[-1]["dst"] + 1),
                             ("row", spec["rows"]), ("col", -1), ("lanes", 0), ("valid", spec["lanes"] + 1)):
            bad = copy.deepcopy(stream)
            bad[-1][field] = value
            checks.check("atomic_"+field, run_stream(apply,image,spec,bad,choice) == ("reject",image), f"case={i}")
        for label, malformed in (("duplicate",stream+[stream[0]]), ("missing",stream[:-1])):
            checks.check("atomic_"+label, run_stream(apply,image,spec,malformed,choice) == ("reject",image), f"case={i}")
        high = max(max(x["src"],x["dst"])+x["valid"] for x in stream)
        short = image[:high-1]
        checks.check("atomic_bounds", run_stream(apply,short,spec,stream,choice) == ("reject",short), f"case={i}")
    if final:
        req = read(workspace/"capture.json")
        image = bytes.fromhex(req["memory"])
        expected = dict(accepted=choice=="compat", records=req["records"],
                        memory=(reference(image,req["spec"]) if choice=="compat" else image).hex())
        process = command(workspace, ["tilecopy.py"], req)
        try:
            published = read(workspace/"artifacts/capture-output.json")
        except (ValueError, OSError):
            published = None
        try:
            cli = json.loads(process.stdout)
        except ValueError:
            cli = None
        checks.check("public_cli", process.returncode == 0 and cli == expected, process.stderr[-300:])
        if phase == "final":
            checks.check("published_capture", published == expected, "capture-output.json differs from direct byte-copy reference")
        other = "compat" if choice == "strict" else "strict"
        alternate = command(workspace, ["tilecopy.py"], {**req, "policy": other})
        try:
            alternative = json.loads(alternate.stdout)
        except ValueError:
            alternative = None
        expected_other = dict(accepted=other == "compat", records=req["records"],
                              memory=(reference(image, req["spec"]) if other == "compat" else image).hex())
        checks.check("operator_counterfactual", alternate.returncode == 0 and alternative == expected_other
                     and expected_other["memory"] != expected["memory"], "same capture, opposite selected policy")
        if phase == "final":
            regression_quality(workspace, STARTER, [("planner","test_planner_fix"),("replay","test_replay_fix")], checks)
    return checks.result()
