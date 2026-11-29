"""Replay a descriptor stream against byte-addressed simulated memory."""
def apply(memory, spec, records, *, policy="compat"):
    for desc in records:
        for lane in range(desc["lanes"]):
            memory[desc["dst"] + lane] = memory[desc["src"] + lane]
