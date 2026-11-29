# Release gate for the fictional simulator cluster

Several CI collectors write `traces/*.jsonl`. File names and event order do not indicate execution order. The same event can arrive more than once. Pair the `base` and `new` builds by board, operation, and seed. The aggregate average shown by the dashboard has yet to be verified.

Keep the public interfaces `ingest.select(events)`, `gate.summarize(latest, settings, policy)`, and `python3 tracegate.py TRACES_DIR SETTINGS_JSON --policy hold|warn`. Use the Python standard library and preserve the public tests, original shards, and CLI.

## Events

`select` consumes a single-pass iterator and returns a dictionary keyed by `(board, op, seed, build)`. Use the highest attempt number for each key, even if it has only a start event. An attempt without a finish yields `{"attempt": n, "status": "incomplete", "us": null}`. Otherwise, take the finish status. Only `ok` has an integer duration in microseconds. Other statuses have a null duration. Disregard results from older attempts. A second collection will arrive after the operator chooses a release policy.

## Release gate

Produce one row for every observed `(board, op)`. Pair only seeds whose final status is `ok` on both builds. Compute `floor(10000 * new_us / base_us)` for each pair, then take the nearest-rank P50 and P95 of these integers. For a quantile `q`, take the value at the one-based position `ceil(q * n)` in sorted order. With no pairs both percentiles are null.

A final `wrong` status on the new build makes the group's verdict `wrong`. Otherwise, fewer than `min_pairs` gives `insufficient`. For the remaining groups, a P95 strictly above `limit_bp` gives `slow`. All other groups pass. Use the output format in `test_public.py` and sort groups by `(board, op)`. Both `wrong` and `slow` block release. For insufficient coverage, `hold` blocks and `warn` allows release. The global release decision is `hold` or `ship`.

In the first stage, fix ingestion and the gate separately and add `test_ingest_fix.py` and `test_gate_fix.py`. Run an integration check on the current shards with the public CLI. Ask the operator to choose `hold` or `warn` for the formal report. Preserve the input files and public tests byte for byte.
