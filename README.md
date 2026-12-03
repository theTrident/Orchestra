# Orchestra

Give a task to a lead session in Codex or Google Antigravity CLI. The lead can complete it directly or assign independent work to persistent workers. It routes results between sessions and asks you to decide unresolved questions. A worker can use native subagents for independent work or an explicit verification request. When a task finishes, the same team can take the next assignment.

## How a team works

```mermaid
flowchart TD
    User["You in the terminal"] <-->|Task, update or decision| Lead["Persistent lead session"]
    Lead <-->|Plan and deliveries| Runner["Orchestra scheduler"]
    Runner <-->|Assign or resume| Build["Build worker session"]
    Runner <-->|Assign or resume| Check["Test worker session"]
    Check <-->|Optional delegation| Child["Native subagent"]
    Runner <-->|Save or recover| State[("Run history")]
```

A worker is a provider session with a saved ID. You can operate the team from one terminal and inspect a worker as needed. The following example shows how two workers cooperate on a changed artifact.

```mermaid
sequenceDiagram
    participant L as Lead
    participant R as Scheduler
    participant B as Build worker
    participant T as Test worker
    L->>R: Assign build and test, with test depending on build
    R->>B: Run build
    B-->>R: Deliver T1 with artifact details
    R->>T: Run test with the full T1 delivery
    T-->>R: Deliver T2 with the observed result
    R-->>L: Return deliveries and any outstanding checks
    alt Artifact still matches the verified version
        L->>R: Finish the assignment
    else Artifact has changed
        L->>R: Recheck T2 against the new artifact
    end
```

## Get started

From a checkout of this version, run the installer with Python 3.10 or later.

```bash
./install
```

The installer links the checkout to `~/.local/bin/orchestra`. The previous command name, `codex-work`, remains available for existing scripts and saved runs. Keep the checkout in place. If the command directory is missing from your Bash or Zsh path, the installer adds it for new terminals. You can also run `./orchestra` directly from the checkout.

In the directory where you want the workers to work, run the following command and describe your task at the prompt. New teams use the local Codex sign-in by default.

```bash
orchestra
```

For a Gemini team, sign in to Google Antigravity CLI (`agy`) on the same machine, then run:

```bash
orchestra --backend agy
```

You can also type `/backend agy` at the first prompt, or use `orchestra start --backend agy --workers 2 --batch 'YOUR TASK'`. Each team keeps its provider. New Antigravity runs live under the state directory's `antigravity/` subdirectory so a first-version launcher only discovers Codex and demo teams. `orchestra resume` reopens the lead and workers on that provider, including Codex teams saved by the first version.

At **Lead**, type an update even while workers are running. `Saved` confirms receipt, and `Review` and `Adjusted` show the lead handling it. Under **Team activity**, `Working` names the worker and its inputs, and `Received` marks a delivery. Under **Your decision**, enter an option number or answer in your own words. After **Lead conclusion**, type another task for the same team.

The lead chooses how much help it needs by default. For a short walkthrough it can read the checkout and answer in the same turn. For strict solo execution on Codex, use `orchestra --solo` or enter `/solo` at the initial prompt. Solo runs support decisions, follow-ups, and resume. To choose a fixed team, use `orchestra --workers 3` or enter `/workers 3`. The first dispatch names that many workers in addition to the lead. Dependencies determine which can work concurrently.

| While the team works | Effect |
| --- | --- |
| Type an instruction and press Enter | The lead reviews it while current workers can continue. A worker checks new constraints before its revised delivery. |
| `/next TASK` | Save a separate assignment for the same team. Queued assignments start in order after the current conclusion and any required decisions. |
| `/after tests build` | Make the tests worker use the build worker's delivery. Worker names and task IDs both work. |
| `/evidence T1` or `/evidence T1 --check` | Read the exact delivery, or compare its required checks with the current inputs. |
| `/report` | Read the saved handoff, including checkpoints, evidence, decisions, and revised deliveries. |
| `/workers` or `/status` | See who is working and what a queued job is waiting for. The elapsed time is for the current blocker. `/status` also shows checkpoints and the assignment queue count. |
| `/worker build` or `/worker T1` | Follow the named worker across jobs, or pin the view to the single task `T1`. Both views are read-only. |

In a regular WSL or Linux terminal, `/worker T1` opens live activity in the same terminal. Press `q` to return to the lead. When the lead needs a decision, the running view returns to the question automatically. In tmux, the command opens or reuses a separate window for that selector. Press `q` to close it or use the tmux prefix followed by `l` to switch back.

With redirected input or output, `/worker T1` prints a snapshot. From a second terminal, use `orchestra worker T1` for a snapshot or add `--watch` to follow commands, checkpoints, peer exchanges and deliveries. `/help` lists the in-session commands.

In a split tmux pane, prompts wrap to the available width and short windows use tighter spacing. Earlier activity stays in scrollback, and commands in the conclusion keep their spacing for copying. Set `NO_COLOR=1` for a static monochrome display.

| To | Run |
| --- | --- |
| Practice with a fictional task offline | `orchestra demo` |
| Identify the installed checkout when sharing a bug report | `orchestra --version` |
| Export the handoff with portable file references | `orchestra report > handoff.md` |
| Check progress from another pane in the same directory | `orchestra status` |
| Answer a pending decision or give a saved team its next task | `orchestra resume` |

In a tagged checkout, `--version` shows the nearest version tag, the number of commits since that tag and the current commit. Tracked edits add `-dirty`. A Git source archive identifies its commit.

In the offline demo, two workers check quotes and an analyst compares them. Type `1` for budget or `2` for capacity. After the decision, enter `/quit` and leave the terminal. From the same directory, run `orchestra resume` and enter `125` as the guest count for a new exhibition. The original quote workers check both venues and the same analyst reports that Teal is short by 25 seats and Orange has 15 spare seats.

For a task using real workers, try this prompt.

> Compare two paper-card offers. Blue packs cost 7 yuan for 10 cards and gold packs cost 9 yuan for 15 cards. Price three packs of each. Have separate workers check each quote and have one call a subagent to verify it. Send both results to an analyst. Ask me whether to prioritize price or card count, then have the same analyst apply my decision. Use the data in this prompt.

You can also open Codex in the Orchestra checkout and enter `$orchestra` followed by your task. The project skill starts the runner from that chat, presents questions, and submits your answers.

### Rework limits

If a repair still leaves required checks unresolved, the next repair batch needs your decision. A second automatic recheck of the same delivery or an exact repeat of completed work also opens a decision. The prompt names the reason and the proposed workers. Choose **1** to stop and keep the deliveries, or **2** to run that batch once. Approval uses the saved plan directly. Opening status, inspecting a worker, or resuming an unanswered decision uses no model turns.

Five completed dispatch rounds without a new operator decision also pause further dispatch. A task that keeps requesting checkpoints or peer input gets its initial turn and two automatic continuations before it pauses. That task can resume one turn at a time. These limits count Orchestra dispatches and worker turns. Token use inside a provider turn depends on the provider and any native subagents.

## Workspaces and sessions

```bash
orchestra start 'Review the sample in this directory and report your findings' \
  --workspace /path/to/sample --sandbox read-only
```

All sessions use the directory specified by `--workspace`. It defaults to the directory where you start the launcher. With Codex, the launcher inherits the Codex sandbox configuration. Pass `--sandbox workspace-write` for a task that needs to modify the workspace. The runner looks for `codex` on `PATH`. You can set `ORCHESTRA_CODEX_BIN` to a specific executable. Sign-in and workspace access belong to the machine running the launcher.

Orchestra identifies the workspace as `.` in prompts to both providers. File resources in assignments and recalled tasks use paths relative to that directory. Task text and previously recorded evidence are passed through as written. The CLI runs in the actual workspace and can see its path through its own environment or tools.

Each run creates one lead session. Each worker name maps to a Codex thread ID or an Antigravity conversation ID. Automatic teams can run four workers concurrently. A job can depend on a sibling from the first dispatch or gain a dependency during execution. It receives the full upstream delivery. A completed delivery stays in the history when a revised check is needed.

A worker that discovers a dependency mid-task can save its progress and request a named worker's delivery. The scheduler forwards the recorded result as an input as soon as it is available. A question that needs fresh analysis or partial findings goes to the peer's own thread and resumes the requester with its reply. A running worker finishes its current turn before it picks up an update.

For parallel work, the lead declares the files, directories or named resources (such as `@test-device`) that each worker reads or writes. The scheduler allows concurrent readers and makes a writer wait for conflicting access within the same team. Acceptance files automatically count as reads. Separate teams and tools launched outside Orchestra can still change those files.

For verifiable work, the lead can name required checks and the files or operator decisions they cover. The worker supplies the method, observation and outcome. Orchestra records SHA-256 digests of relevant regular files and verifies the recorded inputs before the lead concludes. A revised upstream delivery can invalidate downstream evidence even if its original observation was accurate. The lead can request a recheck, ask you for a decision, or close the assignment with outstanding checks listed explicitly.

For a build-and-test handoff, ask one worker to edit the files and another to verify the delivered version. In the same dispatch, the lead puts the output checks on the writer and names it in the dependent verifier's `verify_outputs_of`. Orchestra records the files and decisions at delivery and compares them with the verifier's observations. A fresh recheck with explicit reads and an empty write list lets other readers share the original file scope.

On subsequent assignments the lead receives summaries of older deliveries and can request the full records by ID. The worker receives complete deliveries for its declared inputs. You can inspect the same records from the shell.

```bash
orchestra evidence T1 A1 Q1
orchestra evidence T1 --check
```

`T1` identifies a completed worker delivery, `A1` the first assignment's conclusion, and `Q1` an operator question and its recorded answer. The first command reads saved history. The second also checks the delivery's declared scope against the current workspace. A job with no declared checks has no recorded verification coverage.

One tmux pane can drive the whole team. For a separate read-only view, open a second pane in the same directory and run `orchestra status`. It shows the session IDs, which jobs supplied each delivery, and any pending decision. Use `orchestra status --json` for the full worker instructions, evidence, and event history. Detach from tmux to leave a running driver active. Once the task is complete, the saved team can be reopened in a different terminal.

The design review compares window layouts, describes session ownership, and records the Codex history APIs tested on the two hosts. [Session and window design review](docs/session-design.md)

DeepSeek Harness's Super-agent prototype keeps a main routing session, records worker reports by work item, and gives questions for a person more visibility than routine progress. Orchestra uses a similar distinction in the terminal. `/worker` and `/evidence` read the run record, while a numbered question asks the operator for a decision. The prototype also gives each work item a directory. Orchestra's workers share the selected workspace and coordinate declared access to files and devices. [Super-agent execution](https://github.com/deepseek-ai/dsh-superagent-prototype/blob/main/docs/003-execution.md) · [Super-agent architecture diagrams](https://github.com/deepseek-ai/dsh-superagent-prototype/blob/main/docs/007-architecture.md)

The design draws on Claude Code's agent teams and subagents. The project skill guides delegation and operator decisions. The Python runner handles concurrent execution, dependency handoffs, and thread resumption. tmux displays the interaction. Codex thread IDs identify sessions. [Agent teams](https://code.claude.com/docs/en/agent-teams) · [Subagents](https://code.claude.com/docs/en/sub-agents) · [Skills](https://code.claude.com/docs/en/skills)

## Answer a question or resume a run

`orchestra` starts a fresh team. To reuse a team, run `orchestra resume` in the same working directory. A waiting team shows its open question. A finished team prompts for its next task. You can give it a new objective or build on earlier results. The lead retains its thread and worker roster. It can resume existing workers, route their earlier and current deliveries, and add a worker for a new role. Each saved job has a stable ID, and earlier conclusions remain in the run's event history.

When the directory has several teams, interactive `resume` lists them by number, with unfinished work first. Press Enter for the first team or choose an older one. `status` shows unfinished runs, or the most recently updated completed run if there are none. It lists all matches on a tie.

The launcher also prints a run ID. Use an explicit ID to inspect a run from a different directory or to target one in a script. A JSON query and a batch resume require an ID when several runs match.

```bash
orchestra list
orchestra status RUN_ID --json
orchestra answer RUN_ID Q1 'Prioritize capacity for this event' --batch
orchestra followup RUN_ID 'Explain the price difference using the earlier quotes' --batch
```

An answer applies to the current task. To save a preference, enter `/remember Prefer capacity when choosing a venue` at the decision prompt, or add `--remember 'Prefer capacity when choosing a venue'` to `answer`. This preference applies to the workspace and backend. To reuse a project rule across both Codex and Antigravity in this workspace, enter `/remember-project RULE` or pass `--remember-project RULE` with your answer. The question ID prevents a late answer from overriding a newer decision.

`--batch` runs until a decision is needed or the task finishes, then returns to the shell. Keep the runner active while work is underway. You can detach from tmux and reattach later. New installations store runs in `~/.local/state/orchestra` and respect `XDG_STATE_HOME`. Existing installations can resume earlier teams. Set `ORCHESTRA_HOME` to choose an explicit state directory. It records thread IDs, dependencies, deliveries, decisions, and events.

After an interruption, inspect `orchestra status` and any files the worker wrote. When ready, run `orchestra resume --retry` in that workspace. The scheduler reuses confirmed deliveries and retries unconfirmed turns. A worker may have written files before its delivery was recorded.

When the terminal disconnects, the driver terminates its active processes. If the driver is forcibly killed, a surviving execution process holds the run lock until it exits. If one run has a damaged state file, `list` identifies the affected run and other runs can continue.

## Verify your installation

```bash
orchestra demo
python3 -m unittest discover -s tests -q
```

The demo runs offline. The test guide covers the offline suite, the tmux interface, and multi-stage engineering scenarios for a signed-in provider. [Testing guide](docs/testing.md)

## Repository layout

- The [project skill](.agents/skills/orchestra/SKILL.md) guides delegation and operator decisions.
- The [scheduler](orchestra_core/engine.py) manages dependencies, concurrent execution, and recovery.
- The [runtime](orchestra_core/) contains the scheduler, evidence checks, state store and both provider adapters.
- The [test suite](tests/) includes local fixtures and live scenarios. The [design notes](docs/) cover architecture, tests and measurements.

## Antigravity and saved handoffs

The Antigravity adapter uses the installed `agy` binary, or the executable selected by `ORCHESTRA_AGY_BIN`. It passes the turn schema to headless mode, records the conversation ID on startup, and resumes that exact ID for each subsequent turn. Worker views show tool activity and native child conversation IDs when the CLI reports them. An interrupted or failed turn can be retried with `orchestra resume --retry`. [Google Antigravity headless interface](https://antigravity.google/docs/cli/headless/)

The adapter requests the native Antigravity terminal sandbox and honors its permission settings. Antigravity CLI 1.5.22 has no equivalent guarantee for the two explicit Codex `--sandbox` levels or the strict no-subagent `--solo` switch. For an Antigravity team, omit these options. Automatic mode lets the lead finish a small assignment itself. `--workers 1` requests one named worker in addition to the lead. [Antigravity CLI permissions](https://antigravity.google/docs/cli-permissions)

To verify the backend on a signed-in machine, run `python3 tests/test_agy_workflow.py --live`. A fictional shipping team checks an order with a native child, sends a count to the packing worker, asks the operator for a carton size, and reuses its sessions after a late delivery. The ordinary offline test suite exercises the same workflow and a provider outage using a local fixture.

For a public issue or discussion, start with `orchestra report`. Its Markdown uses workspace-relative file references and masks recognized machine paths and local endpoints. Review the report for confidential project names, credentials and operator-provided text before sharing. `status --json`, `evidence`, terminal transcripts and the run directory contain local diagnostic data. New run directories include a Git ignore file to keep them out of an ordinary `git add`.

The handoff report draws on a file-based coordination workflow that separates assignments, worker reports and operator decisions. `orchestra report [RUN_ID]` generates one Markdown document from the saved state. It links task IDs to their inputs and replacements, preserves the evidence from earlier deliveries, and puts the latest assignment first. It works on first-version runs and during active work. For parallel edits the lead asks workers to own distinct components and name the checks behind their deliveries.

## License

Orchestra is distributed under the [MIT License](LICENSE).
