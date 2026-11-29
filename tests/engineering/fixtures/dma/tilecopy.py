"""JSON stdin/stdout entry point for planning or replaying a single transfer."""
import json
import sys
import planner
import replay


def run(request):
    plan = request["records"] if "records" in request else planner.build(request["spec"])
    memory = bytearray.fromhex(request["memory"])
    try:
        replay.apply(memory, request["spec"], plan, policy=request.get("policy", "compat"))
    except ValueError:
        return {"accepted": False, "memory": memory.hex(), "records": plan}
    return {"accepted": True, "memory": memory.hex(), "records": plan}


if __name__ == "__main__":
    print(json.dumps(run(json.load(sys.stdin)), sort_keys=True))
