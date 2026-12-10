# Worker collaboration and cold-start timing

All measurements use elapsed wall-clock time. The November 28, 2026 Faiss walkthrough measured the interval from launch to the final answer. The regression benchmark measured the interval from dispatch until the scheduler accepted one designated worker's delivery. Each execution plan required the same checked result.

The standalone Codex session finished the Faiss walkthrough first in both paired trials. In all ten matched comparisons with signed-in Codex workers, requesting a peer reply took longer than the solo or independent plan. With scripted workers and balanced regression shards, two workers could deliver earlier than one worker running both shards serially. A single worker running parallel local commands achieved a similar improvement on those shards.

## Reducing coordination time

In automatic mode the lead can use its tools to finish a bounded task itself. `codex-work --solo` explicitly keeps the whole run on one lead thread, including follow-ups. `--workers 1` starts a lead and a separate worker. Fixed teams can still run independent work in parallel. Give each worker a local completion condition and give the lead responsibility for collecting all required results.

When a dependency is known at dispatch, an `@worker` input passes the producer's result into the consumer's first turn. A worker that discovers the need later can save its own evidence and request the producer's delivery. The scheduler passes the recorded result as soon as it is available, including after a retry. A request for a new judgment still goes to the peer for an answer. `/status` reads the saved state and checkpoints without a model turn. [Scheduler](../orchestra_core/engine.py) and [lead instructions](../.agents/skills/orchestra/SKILL.md)

On the same cold Faiss walkthrough, automatic mode took **6:46 before the change and 5:08 after it**. The earlier lead dispatched four workers and recorded four checkpoints. The revised lead completed the guide in one session. Both answers passed all six content checks, including source-verified selectors for individual C++ and Python tests. This was one old-then-new pair using the same model, effort, checkout revision, sandbox and native-subagent setting. It measures writing the guide. The execution trial below measures actually running the commands.

### Scheduling a known downstream job

On December 3, 2026, a scripted order audit measured the full runner call from first dispatch planning through the lead's conclusion. Each lead and worker turn had an 80 ms simulated round trip. One worker returned the count of 42 with its calculation, one independently archived three records, and one verified the count from the first worker's delivery. Archiving used an additional 160 ms. Both plans used three worker turns and produced the same final answer. Seven pairs ran locally in fresh teams, alternating which plan ran first.

| Dispatch plan | Lead turns | Median elapsed (range) | Median wait from count worker's return to verifier start |
| --- | ---: | ---: | ---: |
| Send the verifier after the count and archive finish | 3 | 618.8 ms (610.6–620.4) | 265.8 ms |
| Schedule the verifier in the first dispatch with `@count` | 2 | 438.1 ms (434.6–441.9) | 11.7 ms |

With simulated delays, scheduling the verifier in the first dispatch reduced median elapsed time by 29.2%. It saved one lead turn and let verification overlap archiving. Each trial checked that the verifier received the calculation and that the final answer included all three results. On a real assignment, the time saved depends on provider latency and how much work can overlap.

### Asking a peer versus using its recorded result

Two workers ran disjoint regression shards once each. The designated worker had to deliver both receipts. The only difference in the fixed plan was how it obtained the source worker's receipt. Values are median seconds from dispatch to accepted delivery.

| Workload | Named peer reply, WSL Codex | Recorded result, WSL Codex | Named peer reply, Linux scripted | Recorded result, Linux scripted |
| --- | ---: | ---: | ---: | ---: |
| Balanced, 48 + 48 workflows | 64.73 | 50.44 | 1.629 | 1.613 |
| Busy source, 4 + 80 workflows | 88.58 | 60.39 | 2.243 | 2.234 |

All eight signed-in runs and sixteen scripted runs passed. Reading the recorded delivery reduced total worker model turns from four to three in every signed-in pair. Neither shard was repeated. The consumer delivered earlier in all four signed-in pairs. In the scripted control it delivered earlier in four of eight pairs. Each pair used the same seed, and the order was reversed on the next repetition. These samples measure a request for an existing artifact. A peer answering a new question performs additional work. The matching individual rows have case names `handoff-balanced` and `handoff-busy-source`. [Measurements](worker-timing.csv)

### The CTest worker on the full Faiss workload

The revised five-worker plan gave the build its own worker. One worker ran the two tutorials and the other three ran CTest, the standard Python suite and the separate PyTorch suite. All four downstream jobs depended only on the build. The standard Python suite started about 27 seconds after the build receipt, compared with 98 seconds in the earlier five-worker plan.

The CTest worker delivered in **2:25** from its first work event, compared with **33:12** previously. Its command took 106.36 seconds, compared with 98.42 seconds previously. Both executions produced the same 187 CTest selectors and the same counts of 186 passed, one skipped and zero failures. In the revised run it delivered while the Python suite continued, with one worker turn and zero peer questions. In the earlier run it waited 21:39 for the Python receipt after finishing its own suite. The worker intervals use recorded event timestamps to the nearest second. The command intervals use the helper's monotonic clock.

| Cold five-worker execution | Earlier | Revised |
| --- | ---: | ---: |
| Whole command, through the lead's final answer | 37:59 | 40:27 |
| Standard Python suite, 1,181 cases | 29:14 | 31:20 |
| CPU build | 4:12 | 4:32 |
| Named-worker turns, including peer replies | 9 | 5 |

The whole run took **2:28 longer** in this comparison. The standard Python command itself took **2:06 longer**, and both teams had to wait for that suite. The longest single Python test took 12:49 in the revised run. The two teams each produced six stage receipts covering the build, two tutorials and three suites. The sorted JUnit case lists matched for all three suites, with 1,285 passed, 104 skipped and zero failed across 1,389 cases. Each run used its own empty build directory and new sessions on the same eight logical CPUs with the same model, toolchain, stage commands and test data. One measured run per version shows the effect on that worker and the observed total. It cannot establish a typical end-to-end speedup. [Individual measurements and stage receipts](worker-timing.csv)

## Starting from a new Faiss checkout

Each arm received the original operator prompt in Chinese asking how to run the project and its tests. Both arms used the same workspace instruction to cover a Linux CPU build, a data-free tutorial, the C++ and Python test suites, and concrete test selectors. They inspected the sources and waited for a separate instruction before building or executing the suites.

| Mode | Pair 1 (min:sec) | Pair 2 (min:sec) | Checks per run |
| --- | --- | --- | --- |
| Standalone Codex, one session | 4:24 | 4:53 | 6/6 |
| Lead and five workers | 7:26 | 6:31 | 6/6 |
| Lead and one worker | 12:40 |  | 6/6 |

Five workers took 3:03 longer in pair 1 and 1:38 longer in pair 2. The single sample of the one-worker workflow includes an additional lead thread. The one-worker row is outside the counterbalanced pairs.

Pair 1 ran direct then five. Pair 2 ran five then direct. The direct arm launched one standalone `codex exec` process and one new thread. The five-worker arm launched the normal `codex-work start --batch --workers 5` path with a real lead and five distinct worker threads. Each arm used the same Codex CLI 0.166.0, model `gpt-6.2-astra`, maximum reasoning effort, sandbox, and Codex login on WSL. Native subagents were disabled in both arms to isolate the outer workers. The clock started at process launch and stopped at the final answer. It includes planning, dispatch, model/tool calls and final synthesis. Checkout preparation was outside the timer.

In both five-worker walkthroughs all five workers started in the same batch, and each published a checkpoint and resumed before delivering. There were five checkpoints and zero explicit peer requests in each run. The lead took a further turn after collecting the deliveries. These walkthroughs measure the cost of the whole team arrangement. The fixed-plan worker trials below isolate the explicit peer exchange.

The standalone sessions issued 25 and 43 shell commands. The five workers together issued 164 and 156, excluding any lead work. In both rounds all five workers named `INSTALL.md` in their command arguments, and four named the same CPU CI action file. The five-worker plan expanded the investigation and repeated some source discovery even though the planned tasks started concurrently.

A fixed team size counts named workers in addition to the lead. The protocol requires that many names in the initial dispatch before the lead can finish. In the one-worker run, the worker also checkpointed and resumed before the lead synthesized its delivery. [Fixed-team validation](../orchestra_core/protocol.py)

Every run started with a separate clone of Faiss revision `67048528df15a3c17bb5257b4b5733e9545938a5`, an empty build directory or no build directory, new threads, a fresh workflow store, an empty temporary directory and an empty XDG cache. Compiler caching was disabled. Operating-system page caches were shared and provider-side cache state was outside the experiment's control. One timed arm ran at a time. These are session-cold measurements on one machine.

The six content checks covered a CPU build, runnable example, full CTest command, full standard Python command, a unique CTest selector and a specific Python test. The CTest expressions were checked against the 187-case registration for this revision. The Python selectors were checked against their class and method definitions in each fresh checkout. The checks establish coverage. Other aspects of guide quality were outside the rubric. Both standalone guides answered in Chinese and the workflow guides answered in English under their respective role instructions. The natural answer length and investigation strategy could vary between modes. Full test execution has a different acceptance criterion and duration.

## Executing the full CPU workload from scratch

This separate instruction explicitly required a fresh build, both tutorials and all three test groups. It corresponds to the later request to run the tests. Both arms used frozen local acceptance commands, the same model and matching third-party dependencies. The standalone arm could run independent suites in parallel subprocesses after the build. The five-worker arm could dispatch those stages across its team. The shared instructions suggested that the build worker could also run the C++ tutorial. The team chose that grouping and made the remaining four workers depend on the combined delivery. The standalone helper launched all five post-build stages immediately after the build. This compares the resulting plans at equal workload. A dependency on the build alone would release the test workers earlier.

| Stage | Standalone (min:sec) | Lead and five workers (min:sec) | Acceptance |
| --- | --- | --- | --- |
| Whole command | 34:47 | 37:59 | Six stage receipts per arm |
| Fresh Release build and Python package | 4:11.89 | 4:12.44 | Successful |
| C++ tutorial | 0:38.66 | 0:30.22 | Successful |
| Python tutorial | 0:39.16 | 0:39.02 | Successful |
| All registered CTest cases | 1:36.53 | 1:38.42 | 186 passed, 1 skipped, 0 failed |
| Standard Python suite | 29:24.38 | 29:13.99 | 1078 passed, 103 skipped, 0 failed |
| Separate PyTorch suite | 0:09.86 | 0:09.07 | 21 passed, 0 skipped, 0 failed |

The WSL build used GCC 13.3.0, CMake 3.28.3, Ninja 1.11.1, Python 3.12.3, Release, shared libraries, generic CPU dispatch, Python bindings and CTest, with GPU and MKL disabled. Both arms used the same eight logical CPUs. Compilation used two jobs, and the OpenMP environment requested four threads for the standard Python suite and two elsewhere. Individual tests retained their own thread settings. BLAS thread settings were one. Dependency sources, SWIG and system libraries were pre-provisioned. All Faiss objects, bindings, suite directories and receipts were created afresh in each arm. A per-stage lock serializes duplicate attempts and returns the saved receipt for any stage already finished in that arm. The timers include the model from launch to completion. Stage timers overlap when suites run concurrently. The full-run CSV rows include the validated stage receipts. The JUnit selector lists matched between arms for every suite. There was one measured run per mode, in direct-then-five order.

Artifact timestamps place the start of the standard Python stage about 0.0 s after the build receipt for standalone and 98 s after it for the team. After the last stage receipt the final answer file appeared about 66 s later for standalone and 135 s later for the team. The longest standard Python case in the standalone run was `tests.test_ivf_flat_panorama.TestIndexIVFFlatPanorama.test_exact_match_with_ivf_flat`. JUnit recorded 11:57 for that case in the standalone arm and 11:59 in the team arm. In the pinned Faiss source, `tests/test_ivf_flat_panorama.py` runs two metrics at four probe counts inside that single reported item and trains both index variants on 150,000 vectors for each combination. The five-worker log contains 1 explicit peer request and 2 worker checkpoints.

The CTest command took 98.42 s in the team. The CTest worker's start and accepted delivery were 33:12 apart in the event log. It checkpointed the correct CTest result, polled the Python test log and the overall stage status, then requested the Python receipt from its peer. That request waited 21:39 for a reply while pytest was finishing. The shared acceptance instructions asked for all six receipts before returning, which made the team-wide completion condition visible to individual workers. The other suite continued while this worker waited. A per-worker completion condition would give a different comparison.

## One worker's time to deliver

The benchmark fixes the lead plan and uses the production scheduler, state store, run lock and worker dispatch. With `--live` it also uses the production Codex CLI adapter, structured worker protocol and real thread resumption. The scripted provider executes exactly the same shell work with deterministic decisions. This permits measuring scheduler and shell costs without variable model latency. Compare modes within the same table and case.

Each fictional job runs two disjoint shards drawn from 256 regression workflows. Depending on the seed, those workflows exercise dependent joins, retry after failure, human decisions, rework and independent verification. Each shard emits a challenge-specific receipt only after every selected workflow passes. Acceptance checks compare the worker's final evidence, the source delivery, the receipts in actual successful command output, the recorded peer exchange and the number of distinct worker sessions.

| Mode | How the designated worker gets both receipts | Shards executed | Worker turns |
| --- | --- | ---: | ---: |
| Solo | Run both shards serially in one worker. | 2 | 1 |
| Local parallel | Run both shards in parallel subprocesses inside one worker. | 2 | 1 |
| Independent | Both workers execute their assignments without exchanging results. The designated worker runs both shards to produce the requested combined evidence. The source also runs the right shard. | 3 | 2 |
| Handoff | Wait for the declared source dependency, run the left shard, then combine it with the source delivery. | 2 | 2 |
| Peer | Start the shards together. After its left shard, the designated worker asks for the right receipt. The source answers and the designated worker resumes. | 2 | 4 |
| Recorded delivery | Start both shards. The designated worker requests the source's final receipt, then resumes with that receipt and its own checkpoint. | 2 | 3 |

The duplicate shard in the independent mode follows from this particular requirement that the designated worker deliver both receipts. Other independent tasks can deliver directly to the lead without duplicating work. The local-parallel arm tests whether one worker can obtain the benefit by parallelizing its own commands. The benchmark mode named `solo` runs one worker under a fixed lead plan. The product option `codex-work --solo` runs the lead alone.

### Scripted workers on the Linux test host

| Case (left + right workflows) | Solo | Local parallel | Independent | Handoff | Peer | Peer wait |
| --- | --- | --- | --- | --- | --- | --- |
| short (2 + 2) | 0.164 | 0.140 | 0.170 | 0.197 | 0.120 | 0.002 |
| balanced (48 + 48) | 2.712 | 1.700 | 2.927 | 2.716 | 1.635 | 0.002 |
| long-tail (80 + 4) | 2.271 | 2.223 | 2.402 | 2.308 | 2.157 | 0.002 |
| busy-source (4 + 80) | 2.295 | 2.356 | 2.850 | 2.470 | 2.300 | 2.131 |

The table gives median time from the common dispatch to accepted delivery of the designated worker, including any time waiting to start. Each cell includes four fresh runs. Each set of modes used identical seeds and receipts, with the order reversed on alternating repetitions. No artificial sleep was included in the shard benchmark.

The 80 scripted trials executed 5,896 selected regression workflow instances across the two shards, including repetitions of the right shard in the independent mode. They draw from the 256 existing seeded workflow variants.

The balanced split gives the workers enough independent work to overlap. The local-parallel control shows how much of this benefit a single worker can get from the shell. With a busy source, the designated worker spends much of its elapsed time waiting for that source to finish and answer. Fast scripted decisions remove the provider round trips that can dominate real sessions.

### Signed-in Codex workers on WSL

The next two tables give median delivery times in seconds. Parentheses show how many deliveries passed the acceptance checks. Peer wait includes the source worker's remaining work and its reply. The designated worker then resumes. Each case has two paired repetitions.

| Case | Solo | Peer | Peer wait |
| --- | --- | --- | --- |
| short | 20.99 (2) | 41.83 (2) | 16.64 |
| balanced | 28.30 (2) | 55.82 (2) | 13.12 |
| long-tail | 29.50 (2) | 62.79 (2) | 12.60 |

12 of 12 attempts passed acceptance. Peer delivery took longer in 6 of 6 matched comparisons with solo. The same fictional inputs and model were used in each pair, with the order reversed on the second repetition.

### Two signed-in workers with and without peer requests

| Case | Independent | Peer | Peer wait |
| --- | --- | --- | --- |
| balanced | 29.16 (2) | 57.88 (2) | 18.17 |
| busy-source | 41.19 (2) | 55.70 (2) | 20.75 |

8 of 8 attempts passed acceptance. Peer delivery took longer in 4 of 4 matched comparisons with independent. Both arms used two named worker threads and the identical combined-evidence requirement. The mode order was reversed on the second repetition. The independent arm repeated the right shard to meet that requirement.

## Why the earlier Faiss run took longer

In the earlier Faiss run, the operator added a second instruction to execute the tutorials and suites. The first plan named five workers in automatic team mode. The current scheduler permits four simultaneous workers in this mode. The explicit `/workers 5` setting at the initial prompt or `--workers 5` at launch sets the scheduler limit to five. The ready fifth worker waited 4 min 03 s in the first batch and 3 min 07 s in the next batch. The record contains zero structured peer requests, alongside dependency handoffs, checkpoints and native subagent activity.

The Python worker T9 took 44 min 37 s from dispatch to delivery. Its initial test attempt stopped with an incomplete log, and its successful full retry took 30 min 22.46 s for 1,181 cases, with 1,078 passed and 103 skipped. Two progress instructions changed T9's revision and required fresh worker turns before the delivery could be accepted. The remaining time combines several causes whose individual contributions were unmeasured. The C++ suite reported 105.39 s for 187 cases including one skip. Workers assigned to the tutorials finished earlier while the Python process continued on T9.

The terminal's elapsed clock starts when the current driver begins. Its adjacent worker count describes the activity at that moment. A line showing 20 min 10 s and one active worker therefore gives the drive elapsed time while one worker remains. [Activity clock](../orchestra_core/terminal.py)

## Code review

1. An in-flight lead review delays new worker and peer-reply dispatch even when a slot is free and the waiting task is independent. Existing worker turns continue. A controlled WSL probe with five ready workers released one of four slots during a read-only review. Without a review the fifth worker started within 4 ms in four runs. Holding the lead response for 300 ms moved the start delay to roughly 310 ms. This deliberate hold belongs only to the scheduler probe. [Worker dispatch](../orchestra_core/engine.py)
2. A changed instruction or dependency increments the revision of an unfinished task. When an active turn returns against an older revision, the engine saves its result as a checkpoint so the worker can address the change. Repeating the same active constraint leaves its revision alone. The lead receives the new operator messages and current checkpoints when it reviews an update. Its instructions tell it to answer a progress question with an empty job list. The `/status` and `/worker T9` commands read state directly. [Revision handling](../orchestra_core/coordination.py) and [worker results](../orchestra_core/engine.py)
3. A structured peer request yields the requester's turn. The recipient handles it on its named thread after that thread becomes available. The requester then resumes on its own thread. This can avoid recomputing expensive work, while every model reply and resumption adds latency. A declared dependency directly passes a completed delivery and blocks the dependent worker's start. [Peer request scheduling](../orchestra_core/engine.py) and [Codex process and thread resumption](../orchestra_core/backend.py)

The direction also varies across published systems. In SquidAgent's study, redundant exploration and reconciling independently produced outputs could erase parallel gains. Anthropic observed gains from parallel agents and parallel tool calls on research tasks with many independent sources. Their data describe their own systems. Estimating the frequency for codex-work would require a representative set of its tasks. [SquidAgent study](https://arxiv.org/abs/2610.08647) and [Anthropic engineering report](https://www.anthropic.com/research/multi-agent-research-system)

## Reproduce the worker comparisons

From the project root, run the offline benchmark with scripted workers.

```bash
python3 tests/worker_benchmark.py --repeats 4
```

If Codex CLI is signed in, run the worker comparisons with `--live`.

```bash
python3 tests/worker_benchmark.py --live --cases short balanced long-tail --modes solo peer --repeats 2
python3 tests/worker_benchmark.py --live --cases balanced busy-source --modes independent peer --repeats 2
python3 tests/worker_benchmark.py --live --cases balanced busy-source --modes peer delivery --repeats 2
```

The printed output directory contains per-run state, worker activity and `samples.jsonl`. Use `--seed` to change the fictional inputs and `--out` to name a new result directory. For the same provider configuration, set `ORCHESTRA_CODEX_BIN` to a wrapper that passes `--disable multi_agent -c 'model="gpt-6.2-astra"' -c 'model_reasoning_effort="max"'` before the Codex arguments. The fixed lead is intentionally excluded from model timing in this benchmark. The Faiss walkthrough uses a real lead throughout.

To repeat the walkthrough, make a fresh checkout of the recorded revision for each command. Give both checkouts matching instructions to inspect only local sources, cover the CPU build, runnable example, both full suites and one selector for each, and wait for a separate request to execute. Set new `TMPDIR`, `XDG_CACHE_HOME` and `ORCHESTRA_HOME` directories per arm. Set `CCACHE_DISABLE=1` and set the shell variable `task` to the same prompt and use the pinned CLI wrapper in each checkout. Run the two arms sequentially and reverse their order for the next pair.

```bash
# In the direct checkout
/usr/bin/time -f '%e seconds' "$ORCHESTRA_CODEX_BIN" exec --json --sandbox workspace-write \
  --output-last-message "$TMPDIR/answer.md" "$task" > "$TMPDIR/events.jsonl"

# In the team checkout
/usr/bin/time -f '%e seconds' orchestra start "$task" --batch --workers 5 --sandbox workspace-write
```

The public CSV uses sample aliases for local run IDs. `target_s` runs from batch dispatch to the designated worker's accepted delivery, `after_start_s` begins at its first execution, and `target_active_s` sums its backend turns including tools. `peer_wait_s` is the interval from a structured question to its recorded reply. A recorded-delivery run has zero in that column and can still wait for the source to finish. Its elapsed delivery time includes that wait. `team_s` spans the driver call for the fictional jobs and the whole command for the Faiss walkthrough. In the worker trials, `sessions` counts the named workers and excludes the fixed lead. In Faiss rows it counts all real Codex threads, including any lead. Blank cells identify metrics outside that scenario. The sample sizes support comparisons of these workloads only. [Individual measurements](worker-timing.csv)
