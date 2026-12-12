"""Account for numeric CLI usage without saving prompts or provider payloads."""

FIELDS = ("input_tokens", "output_tokens", "cached_input_tokens", "reasoning_output_tokens")


def counters(raw, provider):
    """Accept complete input/output pairs. Optional breakdowns can be absent."""
    if not isinstance(raw, dict):
        return {}
    aliases = {"cached_input_tokens": "cache_read_tokens", "reasoning_output_tokens": "thinking_tokens"}
    values = {}
    for field in FIELDS:
        value = raw.get(aliases.get(field, field) if provider == "agy" else field)
        if type(value) is int and value >= 0:
            values[field] = value
    if not values.get("input_tokens") and not values.get("output_tokens"):
        return {}
    if "input_tokens" not in values or "output_tokens" not in values:
        return {}
    return values


def interrupt_usage(state, item):
    """Discard only the interrupted session's baseline before its next resume."""
    key = "lead" if item is state["lead"] else f"worker:{item['worker']}"
    row = state.get("usage", {}).get(key)
    if row:
        row.pop("last", None)


def record_usage(state, actor, provider, worker, observation):
    """The driver owns one persistent provider session per role and name."""
    sessions = state.setdefault("usage", {})
    key = f"worker:{actor}" if worker else "lead"
    row = sessions.setdefault(key, dict(actor=actor, role="worker" if worker else "lead", provider=provider,
                                        prompt_bytes=0, turns=0, reported_turns=0))
    row["turns"] += 1
    row["prompt_bytes"] += observation["prompt_bytes"]
    values = counters(observation["tokens"], provider)
    if provider == "codex":
        # Codex exec reports thread totals. Never charge a legacy thread's
        # previous work or bridge a gap in a sequence of measurements.
        last = row.get("last")
        row["last"] = values
        if observation["resumed"]:
            if not last:
                return
            values = {k: v - last[k] for k, v in values.items() if k in last and v >= last[k]}
    if "input_tokens" not in values or "output_tokens" not in values:
        return
    for field in FIELDS:
        previous = row.get(field, 0)
        row[field] = previous + values[field] if previous is not None and field in values else None
    row["reported_turns"] += 1


def usage_report(state):
    """Return measured subtotals with coverage. Missing metrics remain unknown."""
    actors = []
    for key in sorted(state.get("usage", {})):
        row = state["usage"][key]
        actors.append({k: row.get(k) for k in ("actor", "role", "provider", "turns", "reported_turns",
                                                "prompt_bytes", *FIELDS)})
    total = {k: sum(row[k] for row in actors) for k in ("turns", "reported_turns", "prompt_bytes")}
    for field in FIELDS:
        values = [row[field] for row in actors if row["reported_turns"]]
        total[field] = sum(values) if values and None not in values else None
    return dict(actors=actors, total=total)


def usage_text(state):
    report = usage_report(state)
    if not report["actors"]:
        return "No provider calls recorded for this run."
    lines = ["Session  Provider  Measured/Calls  Input  Cached  Output  Reasoning  Prompt bytes"]
    for row in report["actors"] + [report["total"]]:
        name = "Total"
        if "role" in row:
            name = "Lead" if row["role"] == "lead" else f"Worker {row['actor']}"
        fields = ("input_tokens", "cached_input_tokens", "output_tokens", "reasoning_output_tokens", "prompt_bytes")
        counts = "  ".join(str(row[k]) if row[k] is not None else "-" for k in fields)
        lines.append(f"{name}  {row.get('provider', '-')}  {row['reported_turns']}/{row['turns']}  {counts}")
    lines.append("Token counts cover measured calls only. A dash means unavailable.")
    return "\n".join(lines)
