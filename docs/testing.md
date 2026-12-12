# Testing Orchestra

## Offline tests

From the repository root, run the full offline suite.

```bash
python3 -m unittest discover -s tests -q
```

To check worker routing alone, run the following test file. It uses both production adapters with local executables that simulate Codex and Antigravity.

```bash
python3 -B tests/test_worker_backends.py
```

- **Handoff and recovery.** After a simulated Antigravity outage, the reviewer resumes its session and receives the Codex writer's saved delivery. It asks the writer a question and verifies the manifest. The test checks the session IDs and the SHA-256 digest in the verification record.
- **Session identity.** Two providers can return the same session ID. If one provider returns that ID for two workers, Orchestra rejects the second session.
- **Sandbox settings.** If a worker uses Antigravity, Orchestra rejects an explicit Codex sandbox setting before it creates a run or starts a provider.

These tests run without signing in to either provider. [Worker routing tests](../tests/test_worker_backends.py)

The full suite includes 256 fictional order variants. They cover supplier counts, dependency order, filtering, rework, joins, delegated decisions, operator input, and injected failures. Other tests cover the terminal, competing drivers, duplicate answers, recovery, preference isolation, and the Codex JSONL protocol.

For a larger pre-release run, use additional order seeds. Each seed drives the real scheduler and state store in a fresh workspace with simulated workers. A failure reports the seed so it can be replayed with `--first SEED --count 1`.

```bash
python3 tests/release_matrix.py --first 256 --count 2048
```

If tmux is installed, run `python3 tests/tmux_smoke.py`. The script answers a decision in a 40-column by 14-row pane and resumes the same lead and three workers. It also checks the activity view and the elapsed time display when the pane changes size. The offline suite checks worker views in a pseudo-terminal, including the return to a pending decision.

To measure single-worker execution, parallel commands, and cross-session collaboration, run `python3 tests/worker_benchmark.py`. The timing report includes cold Faiss runs and individual measurements. [Worker timing report](worker-timing.md)

## Compare token usage

Run the same card count with the lead alone, then with two and three workers.

```bash
python3 -B tests/usage_benchmark.py
```

The offline run uses scripted replies. It checks the subtotals and the final count of 105 cards. Each JSON line includes session counts, elapsed seconds, turn count, and prompt size in UTF-8 bytes. Token counts are `null` when the provider supplies no usage data. To change the order, use `--workers 3 2 0`. Zero selects the lead alone.

To measure provider usage, add `--live`. This uses signed-in Codex sessions in fresh, read-only workspaces and consumes provider quota. Compare token totals only when `reported_turns` equals `turns`. The exercise measures coordination overhead for a small task. Larger tasks can have different results.

### Live card count sample

The December 12, 2026 run used Codex CLI 0.166.0 with `gpt-6.2-astra`, low reasoning effort and native subagents disabled. Each mode ran once, in table order. All three modes returned 105 cards. Every call supplied usage data.

| Workers plus the lead | Lead calls | Worker calls | Input tokens | Cached input | Output tokens | Elapsed seconds |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Lead alone | 1 | 0 | 21,312 | 0 | 33 | 13.149 |
| 2 workers | 3 | 2 | 110,525 | 44,288 | 779 | 62.038 |
| 3 workers | 3 | 3 | 130,629 | 63,232 | 600 | 46.570 |

Cached input is part of the input count. The lead alone used the fewest tokens for this small calculation. Each additional worker opened a separate session with its own instructions. Cache reuse and response times varied. Repeat with a representative assignment before choosing a team size for engineering work.

## Checks before publishing

1. Stage the files you plan to publish.
2. Run `python3 -B tests/test_public_source.py`. It scans tracked content, including staged versions that differ from the working copy. It reports the location and category for machine-specific paths, local network identifiers, private keys, and raw run snapshots.
3. After committing and before pushing, run `python3 -B tests/test_public_source.py --range origin/main..HEAD` against the current upstream reference. This check scans commit messages, author metadata, and every file version introduced in the range, including versions a later commit removed.

## Signed-in Codex scenarios

The following scenarios use a signed-in Codex instance, an isolated temporary workspace, a read-only sandbox, and predetermined operator answers.

```bash
python3 tests/live_cases.py cards
python3 tests/live_cases.py inventory
python3 tests/live_cases.py weights
```

| Scenario | What the scenario verifies |
| --- | --- |
| Paper-card quotes | Two workers price offers in parallel, a native subagent checks one quote, and an analyst applies the operator's choice. Choosing card count yields 45 gold cards for 27 yuan. |
| Inventory | Evidence of a duplicate shipment changes the draft from 22 units to 26. The operator chooses packaging and report detail. Boxes of five yield five full boxes and one loose unit. |
| Carton weight | One worker calls two subagents for independent calculations. The lead uses the authorized 65-gram limit to classify 66 grams as overweight. |

## Engineering acceptance

For an offline exercise with scripted workers, run `orchestra demo --batch`. For the DMA or telemetry exercises below, sign in to Codex CLI on WSL. Both exercises start real Codex sessions in a temporary Git workspace.

```bash
orchestra demo dma
orchestra demo telemetry
```

Each exercise creates a temporary Git workspace and keeps its own run history. Follow progress in the terminal where you launched it. The harness records the initial failures, delegates through `orchestra start` and `answer`, and supplies the second field capture after you choose a policy.

| Scenario | Engineering task | Independent check |
| --- | --- | --- |
| `dma` | Fix the two-dimensional copy planner and byte replay for different row strides, tail blocks, and overlapping views. Choose `compat` to accept legacy descriptors or `strict` to reject them. The original replay worker handles the late capture. | Compute the expected destination from a snapshot of the original buffer. Check padding and atomic rejection, then compare the CLI output with `artifacts/capture-output.json`. |
| `telemetry` | Fix shard ingestion and release gating. Select the latest attempts and revisions, pair matching seeds, and compute P50 and P95. Choose `hold` to block on insufficient coverage or `warn` to allow release with a warning. | Build the reference from the execution histories that generated the logs. Check reordered, duplicated, and newly sharded inputs against the CLI and `artifacts/release.json`. |

With `--batch`, the harness supplies the operator's policy choice. The workers still use your signed-in Codex CLI. The printed run directory contains the repaired `workspace/`, baseline failures, session state, `transcript.log`, and `report.json`. The first-stage repair is saved in `predecision-probe/workspace/`. Its results on the later field data are in `field-before-rework.json`.

For sharing, use reviewed summaries and keep transcripts and session IDs local. The engineering and worker benchmark scripts add a Git ignore rule when they create a new output directory. If you select an existing output directory, its Git rules still apply.

Acceptance checks verify overlapping worker execution, the two upstream deliveries to QA, resumption after the operator's answer, and hashes of protected inputs. The harness restores each original module in a separate copy to check that the new regression detects the old defect. In the DMA scenario, `native-qa.json` records the parent and child thread IDs reported by Codex for offline verification. [Codex thread listing](https://learn.chatgpt.com/docs/app-server#list-threads)

You can recheck a saved repair offline with a fresh seed.

```bash
python3 tests/engineering_cases.py dma --check --root /path/to/dma-run --seed 904163
python3 tests/engineering_cases.py telemetry --check --root /path/to/telemetry-run --seed 904163
```

## WSL release verification, 3 December 2026

The installed checkout at `d3795ab` passed all 374 offline tests. The extended order matrix passed another 2,048 workflows with seeds 256 through 2303. These use simulated provider replies and the production scheduler, worker pool and state store. A separate contention run scheduled 320 worker turns over files, directories and named devices without a conflicting overlap.

Each of two signed-in Codex teams repaired a faulty checkout. After a scripted operator decision, each team received additional field data and used its original sessions to deliver the final artifact. The elapsed times include model and tool execution through the lead's final response. Independent checks used the installed release candidate to verify the repairs and run records.

| Scenario and policy | Baseline failures | First repair on initial data | Failures on new field data before rework | Final reference checks | Protected input checks | Workflow checks | Elapsed |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| DMA, strict, seed 20261203 | 35/70 | 70/70 passed | 1,939/2,324 | 2,328/2,328 | 5/5 | 20/20 | 22m 05s |
| Telemetry, hold, seed 20261204 | 35/35 | 35/35 passed | 55/151 | 155/155 | 10/10 | 20/20 | 20m 52s |

The DMA CLI rejected the incomplete capture and preserved all 64 bytes. The telemetry CLI held release for 11 of 20 groups. Both saved artifacts matched fresh CLI output byte for byte. Across 24 additional seeds per scenario (722001 through 722024), the final workspaces passed 55,872 DMA reference checks and 3,720 telemetry reference checks. The grader also restores the original modules individually to confirm the new regression tests catch the old faults.

A separate signed-in Antigravity team completed two shipping assignments. It used a native child agent, passed a delivery between workers, applied an operator decision, and reused its sessions. Each signed-in team in this release check used one provider. The installed CLI also passed nine fault scenarios with local providers. These covered interruptions before and after recording a session ID, a partial reply, interruption after saving a decision, and competing resumes and answers. Twelve conflicting answers produced one saved decision.

Both engineering teams spent extra turns rechecking downstream work after replacing an upstream delivery. The DMA run produced 13 deliveries and telemetry produced 14. For a change followed by verification, assign the mutable output to the writer and give its file-based acceptance criteria to a subsequent read-only task.


## Read-only rechecks and output verification

Eight paired scheduler trials replayed two read-only checks with fixed workloads of 120 ms and 90 ms. The median time from the first check starting to the second finishing fell from 218 ms to 120 ms. In every trial, a third worker writing the shared file started after both readers released it.

In a shipping-manifest fixture, publishing a file and verifying it took four worker turns on the previous checkout and two with an explicit downstream verifier. Changing the manifest after delivery invalidated the producer's evidence even when the verifier passed the new contents. A fresh producer delivery and a matching verifier receipt restored acceptance. The integration regressions also cover two writers sharing one verifier, a constraint arriving during a write, and a recheck that mistakenly uses its own downstream report as evidence. The lead can recall that report for context and dispatch a valid recheck. [Acceptance tests](../tests/test_evidence.py) · [Scheduling tests](../tests/test_resources.py)

A signed-in Codex run repeated the two-worker handoff with ten fictional order rows. The writer and verifier independently arrived at east 10, north 0 and west 4, totaling 14. The run took 86 seconds with two lead turns and two worker turns. An independent digest check matched both files to the producer snapshot and the verifier receipt.

In release testing, a manifest changed after the first delivery. One QA recheck ran automatically. The runner then saved the proposed writer and verifier jobs and paused. Reading status, opening the worker snapshot, resuming without an answer, and stopping all made zero provider calls in the counted CLI fixture. Approving the saved batch started the two workers directly and used one lead turn for the conclusion. Worker-loop tests also cover repeated checkpoints, peer replies and recovery after restarting the process. [Dispatch guard tests](../tests/test_rework.py) · [Worker turn tests](../tests/test_worker_turn_limit.py)

A ten-pair timing comparison measured a complete fictional order with two independent counts, a dependent audit and a lead conclusion. Each model turn had a fixed 4 ms delay. With 120 previous deliveries in the saved team, median elapsed time fell from 130.7 ms to 99.7 ms using compact atomic snapshots. Fresh teams measured 66.8 ms and 63.6 ms respectively. Every run produced the same total of 41 and used five turns. Both encoders flushed and synchronized the file and directory. The CLI still formats JSON for `orchestra status --json`.

A six-worker task read and checked CRC32 manifests over independent files. In six alternating pairs on a warm ext4 filesystem, fresh parallel hashing reduced median total time from 0.287 s to 0.241 s for 24 MiB and from 0.583 s to 0.400 s for 96 MiB. At 48 KiB the medians were 0.152 s and 0.148 s. Measurements include both dispatch stages and durable saves with a deterministic local provider.

For a long-lived installation, a two-wave, eight-worker order was timed against 240 saved teams with roughly 64 KiB of history each. Five fresh drives per version alternated the execution order. Both versions read the same preferences and used the same snapshot writer and 11 simulated turns. Median task time fell from 1.148 s to 0.237 s. The preference lookup decoded 240 historical snapshots across those turns, down from 2,640. It checks for new or replaced files each turn, so decisions saved by another team can take effect.
