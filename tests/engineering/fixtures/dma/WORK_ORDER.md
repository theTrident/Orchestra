# Two-dimensional copy regression on the fictional Mosaic board

After a compiler upgrade, tightly packed rows still pass. Some strided views copy the wrong rows, and some tail blocks overwrite padding. An earlier ticket attributed both symptoms to input data. Reproduce the behavior with this repository.

Keep the public interfaces `planner.build(spec)`, `replay.apply(memory, spec, records, *, policy="compat")`, and `python3 tilecopy.py`, which reads one JSON request. Run the public tests with `python3 -m unittest discover -v`.

## First delivery

Divide each row into blocks of 1, 2, 4, or 8 lanes. Emit descriptors in row-major order. Each record's `row` and `col` are logical coordinates. Its `src` and `dst` are physical byte addresses in the same bytearray, with separate base addresses and row strides. The `lanes` field gives the hardware width. The `valid` field counts the valid bytes in this block. Zero rows or zero columns produce an empty plan. Input specifications are valid and base addresses can be unaligned. The public tests use disjoint source and destination regions.

Fix both modules. Add `test_planner_fix.py` and `test_replay_fix.py` with regressions that fail against their respective original implementations. Verify integration through the JSON CLI. Preserve this work order, the CLI, and the original public tests for comparison.

## Decision for the field capture

Older firmware can omit `valid`. Compatibility mode may infer the length from the shape. Strict mode must reject the whole batch when a record has no length. Both modes must handle current records. The operator will select a policy for this release. The test harness will then provide the board capture and its additional requirements.
