# codex-work

Give a task to a lead session in Codex or Google Antigravity CLI. The lead can complete it directly or assign independent work to persistent workers. It routes results between sessions and asks you to decide unresolved questions. A worker can use native subagents for independent work or an explicit verification request. When a task finishes, the same team can take the next assignment.

## Get started

With Python 3.10 or later installed, clone the project and run the installer.

```bash
git clone https://github.com/theTrident/codex-work.git
cd codex-work
./install
```

The installer links the checkout to `~/.local/bin/codex-work`. Keep the checkout in place. If the command directory is missing from your Bash or Zsh path, the installer adds it for new terminals. You can also run `./codex-work` directly from the checkout.

In the directory where you want the workers to work, run the following command and describe your task at the prompt. New teams use the local Codex sign-in by default.

```bash
codex-work
```

For a Gemini team, sign in to Google Antigravity CLI (`agy`) on the same machine, then run:

```bash
codex-work --backend agy
```

You can also type `/backend agy` at the first prompt, or use `codex-work start --backend agy --workers 2 --batch 'YOUR TASK'`. Each team keeps its provider. New Antigravity runs live under the state directory's `antigravity/` subdirectory so a first-version launcher only discovers Codex and demo teams. `codex-work resume` reopens the lead and workers on that provider, including Codex teams saved by the first version.

At **Lead**, type an update even while workers are running. `Saved` confirms receipt, and `Review` and `Adjusted` show the lead handling it. Under **Team activity**, `Working` names the worker and its inputs, and `Received` marks a delivery. Under **Your decision**, enter an option number or answer in your own words. After **Lead conclusion**, type another task for the same team.

The lead chooses how much help it needs by default. For a short walkthrough it can read the checkout and answer in the same turn. For strict solo execution on Codex, use `codex-work --solo` or enter `/solo` at the initial prompt. Solo runs support decisions, follow-ups, and resume. To choose a fixed team, use `codex-work --workers 3` or enter `/workers 3`. The first dispatch names that many workers in addition to the lead. Dependencies determine which can work concurrently.

| While the team works | Effect |
| --- | --- |
| Type an instruction and press Enter | The lead reviews it while current workers can continue. A worker checks new constraints before its revised delivery. |
| `/next TASK` | Save a separate assignment for the same team. Queued assignments start in order after the current conclusion and any required decisions. |
| `/after tests build` | Make the tests worker use the build worker's delivery. Worker names and task IDs both work. |
| `/report` | Read the saved handoff, including checkpoints, evidence, decisions, and revised deliveries. |
| `/workers` or `/status` | Read progress directly in the main window. Status includes saved checkpoints, pending inputs, and the queue count. |
| `/worker build` or `/worker T1` | Open a live, read-only tmux window for that worker. Reopening it selects the same window. Press `q` to close it, or use the tmux prefix followed by `l` to switch back. |

The worker view shows its assignment, reported commands and output, checkpoints, peer exchanges and delivery evidence. Outside tmux, `/worker` shows a snapshot. Use `codex-work worker NAME --watch` in another terminal for a live view. `/help` lists the in-session commands.

In a split tmux pane, prompts wrap to the available width and short windows use tighter spacing. Earlier activity stays in scrollback, and commands in the conclusion keep their spacing for copying. Set `NO_COLOR=1` for a static monochrome display.

| To | Run |
| --- | --- |
| Practice with a fictional task offline | `codex-work demo` |
| Export the saved handoff as Markdown | `codex-work report > handoff.md` |
| Check progress from another pane in the same directory | `codex-work status` |
| Answer a pending decision or give a saved team its next task | `codex-work resume` |

In the offline demo, two workers check quotes and an analyst compares them. Type `1` for budget or `2` for capacity. After the decision, enter `/quit` and leave the terminal. From the same directory, run `codex-work resume` and enter `125` as the guest count for a new exhibition. The original quote workers check both venues and the same analyst reports that Teal is short by 25 seats and Orange has 15 spare seats.

For a task using real workers, try this prompt.

> Compare two paper-card offers. Blue packs cost 7 yuan for 10 cards and gold packs cost 9 yuan for 15 cards. Price three packs of each. Have separate workers check each quote and have one call a subagent to verify it. Send both results to an analyst. Ask me whether to prioritize price or card count, then have the same analyst apply my decision. Use the data in this prompt.

You can also open Codex in the `tt-workflow` project and enter `$tt-workflow` followed by your task. The project skill starts the runner from that chat, presents questions, and submits your answers.

## Workspaces and sessions

```bash
codex-work start 'Review the sample in this directory and report your findings' \
  --workspace /path/to/sample --sandbox read-only
```

All sessions use the directory specified by `--workspace`. It defaults to the directory where you start the launcher. With Codex, the launcher inherits the Codex sandbox configuration. Pass `--sandbox workspace-write` for a task that needs to modify the workspace. The runner looks for `codex` on `PATH`. You can set `TT_CODEX_BIN` to a specific executable. Sign-in and workspace access belong to the machine running the launcher.

Each run creates one lead session. Each worker name maps to a Codex thread ID or an Antigravity conversation ID. Automatic teams can run four workers concurrently. A job can depend on a sibling from the first dispatch or gain a dependency during execution. It receives the full upstream delivery. A completed delivery stays in the history when a revised check is needed.

Each worker delivers when its own assigned checks pass. The lead gathers the team's results. A worker that discovers a dependency mid-task can save its progress and request a named worker's delivery. The scheduler forwards the recorded result as an input as soon as it is available. A question that needs fresh analysis or partial findings goes to the peer's own thread and resumes the requester with its reply. A running worker finishes its current turn before it picks up an update.

One tmux pane can drive the whole team. For a separate read-only view, open a second pane in the same directory and run `codex-work status`. It shows the session IDs, which jobs supplied each delivery, and any pending decision. Use `codex-work status --json` for the full worker instructions, evidence, and event history. Detach from tmux to leave a running driver active. Once the task is complete, the saved team can be reopened in a different terminal.

The design review compares window layouts, describes session ownership, and records the Codex history APIs tested on the two hosts. [Session and window design review](docs/session-design.md)

The design draws on Claude Code's agent teams and subagents. The project skill guides delegation and operator decisions. The Python runner handles concurrent execution, dependency handoffs, and thread resumption. tmux displays the interaction. Codex thread IDs identify sessions. [Agent teams](https://code.claude.com/docs/en/agent-teams) · [Subagents](https://code.claude.com/docs/en/sub-agents) · [Skills](https://code.claude.com/docs/en/skills)

## Answer a question or resume a run

`codex-work` starts a fresh team. To reuse a team, run `codex-work resume` in the same working directory. A waiting team shows its open question. A finished team prompts for its next task. You can give it a new objective or build on earlier results. The lead retains its thread and worker roster. It can resume existing workers, route their earlier and current deliveries, and add a worker for a new role. Each saved job has a stable ID, and earlier conclusions remain in the run's event history.

When the directory has several teams, interactive `resume` lists them by number, with unfinished work first. Press Enter for the first team or choose an older one. `status` shows unfinished runs, or the most recently updated completed run if there are none. It lists all matches on a tie.

The launcher also prints a run ID. Use an explicit ID to inspect a run from a different directory or to target one in a script. A JSON query and a batch resume require an ID when several runs match.

```bash
codex-work list
codex-work status RUN_ID --json
codex-work answer RUN_ID Q1 'Prioritize capacity for this event' --batch
codex-work followup RUN_ID 'Explain the price difference using the earlier quotes' --batch
```

An answer applies to the current task. To save a preference, enter `/remember Prefer capacity when choosing a venue` at the decision prompt, or add `--remember 'Prefer capacity when choosing a venue'` to `answer`. Preferences are scoped to the workspace and backend. The question ID prevents a late answer from overriding a newer decision.

`--batch` runs until a decision is needed or the task finishes, then returns to the shell. Keep the runner active while work is underway. You can detach from tmux and reattach later. Run state defaults to `~/.local/state/tt-workflow`, follows `XDG_STATE_HOME`, and can be overridden with `TT_WORKFLOW_HOME`. It records thread IDs, dependencies, deliveries, decisions, and events.

After an interruption, inspect `codex-work status` and any files the worker wrote. When ready, run `codex-work resume --retry` in that workspace. The scheduler reuses confirmed deliveries and retries unconfirmed turns. A worker may have written files before its delivery was recorded.

When the terminal disconnects, the driver terminates its active processes. If the driver is forcibly killed, a surviving execution process holds the run lock until it exits. If one run has a damaged state file, `list` identifies the affected run and other runs can continue.

## Run the tests

```bash
python3 -m unittest discover -s tests -q
```

To compare a single worker, parallel commands and cross-session collaboration, run `python3 tests/worker_benchmark.py`. The [worker timing review](docs/worker-timing.md) includes cold Faiss runs and individual measurements.

The offline suite uses fictional data. Its 256 order variants cover supplier counts, dependency order, filtering, rework, joins, delegated decisions, and operator input. Some inject failures. Other tests cover the terminal interface, competing drivers, duplicate answers, recovery, preference isolation, and the Codex JSONL protocol.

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
codex-work demo dma
codex-work demo telemetry
```

Each exercise creates a temporary Git workspace and keeps its own run history. Follow progress in the terminal where you launched it. The harness records the initial failures, delegates through `codex-work start` and `answer`, and supplies the second field capture after you choose a policy.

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

## Code entry points

- The [project skill](.agents/skills/tt-workflow/SKILL.md) guides delegation and operator decisions.
- The [scheduler](ttwf/engine.py) manages dependencies, concurrent execution, and recovery.
- The [Codex adapter](ttwf/backend.py) starts threads with `codex exec --json`, continues them with `exec resume`, and checks that each turn completed.

## Antigravity and saved handoffs

The Antigravity adapter uses the installed `agy` binary, or the executable selected by `TT_AGY_BIN`. It passes the turn schema to headless mode, records the conversation ID on startup, and resumes that exact ID for each subsequent turn. Worker views show tool activity and native child conversation IDs when the CLI reports them. An interrupted or failed turn can be retried with `codex-work resume --retry`. [Google Antigravity headless interface](https://antigravity.google/docs/cli/headless/)

The adapter requests the native Antigravity terminal sandbox and honors its permission settings. Antigravity CLI 1.5.22 has no equivalent guarantee for the two explicit Codex `--sandbox` levels or the strict no-subagent `--solo` switch. For an Antigravity team, omit these options. Automatic mode lets the lead finish a small assignment itself. `--workers 1` requests one named worker in addition to the lead. [Antigravity CLI permissions](https://antigravity.google/docs/cli-permissions)

To verify the backend on a signed-in machine, run `python3 tests/test_agy_workflow.py --live`. A fictional shipping team checks an order with a native child, sends a count to the packing worker, asks the operator for a carton size, and reuses its sessions after a late delivery. The ordinary offline test suite exercises the same workflow and a provider outage using a local fixture.

The handoff report draws on a file-based coordination workflow that separates assignments, worker reports and operator decisions. `codex-work report [RUN_ID]` generates one Markdown document from the saved state. It links task IDs to their inputs and replacements, preserves the evidence from earlier deliveries, and puts the latest assignment first. It works on first-version runs and during active work. For parallel edits the lead asks workers to own distinct components and name the checks behind their deliveries.
