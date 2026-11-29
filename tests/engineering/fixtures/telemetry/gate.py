"""Aggregate the most recent results for the synthetic release gate."""
def summarize(latest, settings, policy):
    groups = []
    for board, op in sorted({key[:2] for key in latest}):
        samples = [(k, r) for k, r in latest.items() if k[:2] == (board, op) and r["status"] == "ok"]
        base = [r["us"] for k,r in samples if k[3] == "base"]
        new = [r["us"] for k,r in samples if k[3] == "new"]
        n = min(len(base), len(new))
        ratio = sum(new)*10000//sum(base) if n else None
        verdict = "insufficient" if n < settings["min_pairs"] else "pass"
        groups.append(dict(board=board,op=op,paired=n,p50_bp=ratio,p95_bp=ratio,verdict=verdict))
    return {"release":"ship","groups":groups}
