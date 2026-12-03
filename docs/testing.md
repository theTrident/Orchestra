# Testing Orchestra

```bash
python3 -m unittest discover -s tests -q
```

To compare a single worker, parallel commands and cross-session collaboration, run `python3 tests/worker_benchmark.py`. The [worker timing review](worker-timing.md) includes cold Faiss runs and individual measurements.

Before publishing, stage the intended files and run `python3 -B tests/test_public_source.py`. It checks tracked content for machine-specific paths, local network identifiers, private keys and raw run snapshots, including staged content that differs from the working copy. The same check runs in the offline suite. After committing, run `python3 -B tests/test_public_source.py --range origin/main..HEAD` against the current upstream reference before pushing. It checks introduced file versions, commit messages and author metadata, including content removed by a later commit. Findings list the affected location and category.

The offline suite uses fictional data. Its 256 order variants cover supplier counts, dependency order, filtering, rework, joins, delegated decisions, and operator input. Some inject failures. Other tests cover the terminal interface, competing drivers, duplicate answers, recovery, preference isolation, and the Codex JSONL protocol.

For a larger pre-release run, use additional order seeds. Each seed drives the real scheduler and state store in a fresh workspace with simulated workers. A failure reports the seed so it can be replayed with `--first SEED --count 1`.

```bash
python3 tests/release_matrix.py --first 256 --count 2048
```

With tmux installed, `python3 tests/tmux_smoke.py` checks the activity view, answers a decision in a 40-column by 14-row pane, and resumes the same lead and three workers. A file-controlled worker also exercises the elapsed display during a resize. The offline suite uses a pseudo-terminal to check the same worker views outside tmux, including returning to a pending decision.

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

To try a task that modifies code and asks for a release decision, run either command in a signed-in WSL shell.

```bash
orchestra demo dma
orchestra demo telemetry
```

Each exercise creates a temporary Git workspace and keeps its own run history. Follow progress in the terminal where you launched it. The harness records the initial failures, delegates through `orchestra start` and `answer`, and supplies the second field capture after you choose a policy.

| Scenario | Engineering task | Independent check |
| --- | --- | --- |
| `dma` | Fix the two-dimensional copy planner and byte replay for different row strides, tail blocks, and overlapping views. Choose `compat` to accept legacy descriptors or `strict` to reject them. The original replay worker handles the late capture. | Compute the expected destination from a snapshot of the original buffer. Check padding and atomic rejection, then compare the CLI output with `artifacts/capture-output.json`. |
| `telemetry` | Fix shard ingestion and release gating. Select the latest attempts and revisions, pair matching seeds, and compute P50 and P95. Choose `hold` to block on insufficient coverage or `warn` to allow release with a warning. | Build the reference from the execution histories that generated the logs. Check reordered, duplicated, and newly sharded inputs against the CLI and `artifacts/release.json`. |

Pass `--batch` to use the scenario's simulated operator decision. The printed run directory contains the repaired `workspace/`, baseline failures, session state, `transcript.log`, and `report.json`. The first-stage repair is saved in `predecision-probe/workspace/`. Its results on the later field data are in `field-before-rework.json`.

For sharing, use reviewed summaries and keep transcripts and session IDs local. The engineering and worker benchmark scripts add a Git ignore rule when they create a new output directory. If you select an existing output directory, its Git rules still apply.

Acceptance checks verify overlapping worker execution, the two upstream deliveries to QA, resumption after the operator's answer, and hashes of protected inputs. The harness restores each original module in a separate copy to check that the new regression detects the old defect. In the DMA scenario, `native-qa.json` records the parent and child thread IDs reported by Codex for offline verification. [Codex thread listing](https://learn.chatgpt.com/docs/app-server#list-threads)

You can recheck a saved repair offline with a fresh seed.

```bash
python3 tests/engineering_cases.py dma --check --root /path/to/dma-run --seed 904163
python3 tests/engineering_cases.py telemetry --check --root /path/to/telemetry-run --seed 904163
```

## WSL release verification, 3 December 2026

The installed checkout at `d3795ab` passed all 374 offline tests. The extended order matrix passed another 2,048 workflows with seeds 256 through 2303. These use simulated provider replies and the production scheduler, worker pool and state store. A separate contention run scheduled 320 worker turns over files, directories and named devices without a conflicting overlap.

Two signed-in Codex teams each repaired a faulty checkout, reached an operator decision, received additional field data, and used the original sessions to deliver a final artifact. The operator choices were scripted. Times include model and tool execution through the final lead response. The completed repairs and run records were checked independently with the installed release candidate.

| Scenario and policy | Baseline failures | First repair on initial data | Failures on new field data before rework | Final reference checks | Protected input checks | Workflow checks | Elapsed |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| DMA, strict, seed 20261203 | 35/70 | 70/70 passed | 1,939/2,324 | 2,328/2,328 | 5/5 | 20/20 | 22m 05s |
| Telemetry, hold, seed 20261204 | 35/35 | 35/35 passed | 55/151 | 155/155 | 10/10 | 20/20 | 20m 52s |

The DMA CLI rejected the incomplete capture and preserved all 64 bytes. The telemetry CLI held release for 11 of 20 groups. Both saved artifacts matched fresh CLI output byte for byte. Across 24 additional seeds per scenario (722001 through 722024), the final workspaces passed 55,872 DMA reference checks and 3,720 telemetry reference checks. The grader also restores the original modules individually to confirm the new regression tests catch the old faults.

Signed-in Antigravity completed the two-assignment shipping scenario with a native child agent, a worker-to-worker handoff, an operator decision and session reuse. The installed CLI also passed nine additional fault scenarios with local providers. These covered interruption before and after a session ID was recorded, a partial reply, interruption after a decision commit, and competing resumes and answers. Twelve conflicting answers produced one saved decision.

Both engineering teams spent extra turns rechecking downstream work after replacing an upstream delivery. The DMA run produced 13 deliveries and telemetry produced 14. For a change followed by verification, assign the mutable output to the writer and give its file-based acceptance criteria to a subsequent read-only task.


## Read-only rechecks and output verification

Eight paired scheduler trials replayed two read-only checks with fixed workloads of 120 ms and 90 ms. The median time from the first check starting to the second finishing fell from 218 ms to 120 ms. In every trial, a third worker writing the shared file started after both readers released it.

In a shipping-manifest fixture, publishing a file and verifying it took four worker turns on the previous checkout and two with an explicit downstream verifier. Changing the manifest after delivery invalidated the producer's evidence even when the verifier passed the new contents. A fresh producer delivery and a matching verifier receipt restored acceptance. The integration regressions also cover two writers sharing one verifier, a constraint arriving during a write, and a recheck that mistakenly uses its own downstream report as evidence. The lead can recall that report for context and dispatch a valid recheck. [Acceptance tests](../tests/test_evidence.py) · [Scheduling tests](../tests/test_resources.py)

A signed-in Codex run repeated the two-worker handoff with ten fictional order rows. The writer and verifier independently arrived at east 10, north 0 and west 4, totaling 14. The run took 86 seconds with two lead turns and two worker turns. An independent digest check matched both files to the producer snapshot and the verifier receipt.

In release testing, a manifest changed after the first delivery. One QA recheck ran automatically. The runner then saved the proposed writer and verifier jobs and paused. Reading status, opening the worker snapshot, resuming without an answer, and stopping all made zero provider calls in the counted CLI fixture. Approving the saved batch started the two workers directly and used one lead turn for the conclusion. Worker-loop tests also cover repeated checkpoints, peer replies and recovery after restarting the process. [Dispatch guard tests](../tests/test_rework.py) · [Worker turn tests](../tests/test_worker_turn_limit.py)

A ten-pair timing comparison measured a complete fictional order with two independent counts, a dependent audit and a lead conclusion. Each model turn had a fixed 4 ms delay. With 120 previous deliveries in the saved team, median elapsed time fell from 130.7 ms to 99.7 ms using compact atomic snapshots. Fresh teams measured 66.8 ms and 63.6 ms respectively. Every run produced the same total of 41 and used five turns. Both encoders flushed and synchronized the file and directory. The CLI still formats JSON for `orchestra status --json`.

A six-worker task read and checked CRC32 manifests over independent files. In six alternating pairs on a warm ext4 filesystem, fresh parallel hashing reduced median total time from 0.287 s to 0.241 s for 24 MiB and from 0.583 s to 0.400 s for 96 MiB. At 48 KiB the medians were 0.152 s and 0.148 s. Measurements include both dispatch stages and durable saves with a deterministic local provider.

For a long-lived installation, a two-wave, eight-worker order was timed against 240 saved teams with roughly 64 KiB of history each. Five fresh drives per version alternated the execution order. Both versions read the same preferences and used the same snapshot writer and 11 simulated turns. Median task time fell from 1.148 s to 0.237 s. The preference lookup decoded 240 historical snapshots across those turns, down from 2,640. It checks for new or replaced files each turn, so decisions saved by another team can take effect.
