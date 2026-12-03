# Testing Orchestra

```bash
python3 -m unittest discover -s tests -q
```

To compare a single worker, parallel commands and cross-session collaboration, run `python3 tests/worker_benchmark.py`. The [worker timing review](worker-timing.md) includes cold Faiss runs and individual measurements.

The offline suite uses fictional data. Its 256 order variants cover supplier counts, dependency order, filtering, rework, joins, delegated decisions, and operator input. Some inject failures. Other tests cover the terminal interface, competing drivers, duplicate answers, recovery, preference isolation, and the Codex JSONL protocol.

For a larger pre-release run, use additional order seeds. Each seed drives the real scheduler and state store in a fresh workspace with simulated workers. A failure reports the seed so it can be replayed with `--first SEED --count 1`.

```bash
python3 tests/release_matrix.py --first 256 --count 2048
```

With tmux installed, `python3 tests/tmux_smoke.py` checks the activity view, answers a decision in a 40-column by 14-row pane, and resumes the same lead and three workers. A file-controlled worker also exercises the elapsed display during a resize.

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

Acceptance checks verify overlapping worker execution, the two upstream deliveries to QA, resumption after the operator's answer, and hashes of protected inputs. The harness restores each original module in a separate copy to check that the new regression detects the old defect. In the DMA scenario, `native-qa.json` records the parent and child thread IDs reported by Codex for offline verification. [Codex thread listing](https://learn.chatgpt.com/docs/app-server#list-threads)

You can recheck a saved repair offline with a fresh seed.

```bash
python3 tests/engineering_cases.py dma --check --root /path/to/dma-run --seed 904163
python3 tests/engineering_cases.py telemetry --check --root /path/to/telemetry-run --seed 904163
```
