# Orchestra user manual

Use Orchestra to give an assignment to a lead, coordinate workers in one project directory, and inspect the evidence behind their conclusion. One terminal drives the run. Other terminals can follow the same run while it works.

| If you want to… | Start here |
| --- | --- |
| Try the workflow without a provider account | [Complete an offline run](#complete-an-offline-run) |
| Have one provider write and another review | [Run a writer and an independent reviewer](#run-a-writer-and-an-independent-reviewer) |
| Work across terminal windows | [Operate a running team](#operate-a-running-team) |
| Decide whether a change passed | [Verify a delivery](#verify-a-delivery) |
| Resume after a disconnect or failed turn | [Recover an interrupted run](#recover-an-interrupted-run) |
| Give a colleague a handoff | [Export a handoff](#export-a-handoff) |

## Install and choose a workspace

Use Python 3.10 or later on Linux or Windows Subsystem for Linux (WSL). From the Orchestra checkout, run the installer as your own user.

```bash
python3 --version
./install
```

The installer links `orchestra` and the compatibility name `codex-work` into `~/.local/bin`. Keep the checkout in its original directory. If the installer updates your Bash or Zsh startup files, open a new terminal. Verify which command you will run.

```bash
command -v orchestra
orchestra --version
```

For a live assignment, start in the project you want the team to inspect. All workers share that directory. With `orchestra start`, you can also select an existing directory with `--workspace DIR`. For a Git project, run `git status --short --branch` before starting. This identifies the branch and edits already present in the worktree.

### Select access before starting a live team

| Team | How to select access |
| --- | --- |
| All sessions use Codex | Use `--sandbox read-only` for inspection or `--sandbox workspace-write` for edits. Omitting the flag uses local Codex settings. |
| The lead or any worker uses Antigravity | Omit `--sandbox`. Orchestra requests the native terminal sandbox for each Antigravity session. Codex sessions use local Codex settings. The CLI rejects an explicit Codex sandbox level for this team. |
| The project requires a read-only filesystem policy for all sessions | Use an all-Codex team with `--sandbox read-only`. A role named `reviewer` alone does not enforce this policy. |

Live runs use the provider CLIs installed and signed in on this machine. The supported provider selectors are `codex` and `agy` (Google Antigravity). Check which executable your shell resolves with `command -v codex` or `command -v agy`. To select a trusted installation explicitly, set `ORCHESTRA_CODEX_BIN` or `ORCHESTRA_AGY_BIN`.

Choose providers approved for the project data. Workers can receive task text, upstream deliveries, operator decisions, and relevant file contents. Provider processes inherit the launch environment. Keep unrelated credentials out of the workspace and the launching shell. Keep publishing credentials outside the run if the team should only prepare a change. Inspect the diff and choose the destination before authorizing a push or upload. [Provider launch](../orchestra_core/backend.py) · [Antigravity adapter](../orchestra_core/antigravity.py)

## Complete an offline run

In a fresh terminal, run these examples in order. The temporary workspace and state directory keep this practice run separate from your projects. The plain `demo` command works without provider sign-in.

```bash
practice=$(mktemp -d)
mkdir "$practice/work"
export ORCHESTRA_HOME="$practice/state"
cd "$practice/work"
orchestra demo --batch
```

The team compares two venues. It prints a run ID and returns to the shell with question `Q1` open. Capture the ID from this practice workspace and inspect the first delivery.

```bash
run_id=$(orchestra status --json | python3 -c 'import json, sys; print(json.load(sys.stdin)["id"])')
orchestra status "$run_id"
orchestra worker T1 --run "$run_id"
```

Choose option 2 to prioritize capacity. Then give the same team a new guest count.

```bash
orchestra answer "$run_id" Q1 2 --batch
orchestra followup "$run_id" 125 --batch
orchestra evidence T1 A1 Q1 --run "$run_id"
orchestra report "$run_id"
```

For 125 guests, Teal is short by 25 seats. Orange has 15 seats to spare. The report shows the latest assignment first. The run ID stays the same. Open a fresh terminal for your real project so it uses your usual state directory.

**Offline and live demos.** The plain `orchestra demo --batch` uses the offline venue example. The named exercises `orchestra demo dma` and `orchestra demo telemetry` invoke signed-in Codex. For those exercises, `--batch` simulates operator decisions and still uses the live provider. [Testing guide](testing.md)

## Run a writer and an independent reviewer

For the following live example, use a disposable checkout of a Python project with a failing test. Confirm that both providers may receive the project data. Run the command from that checkout.

```bash
orchestra start --backend codex --worker writer=codex --worker reviewer=agy \
  'Fix the failing test in this checkout. Have writer reproduce the failure and edit the implementation. Assign reviewer to verify the delivered files independently. Require a regression for the original failure and a boundary case. Record the commands, observations, and files checked. Leave the changes in the worktree for my review.'
```

Look for three things in the plan and deliveries.

1. The writer records the failing case before changing the implementation.
2. The reviewer's task depends on the writer's delivery and checks the changed files. Ask the lead to assign the reviewer as the output verifier.
3. The reviewer runs the checks and records what happened. A useful boundary case passes on the intended fix and fails on a plausible partial fix.

For example, a change might reject stale evidence during planning but still accept it when a worker asks a peer. An independent test can exercise the peer request directly. A passing plan test covers only the first path.

To start with a single read-only inspection, use a Codex lead alone.

```bash
orchestra start --backend codex --solo --sandbox read-only \
  'Trace the failing test to its implementation. Report the relevant files and assumptions.'
```

### Choose the team size

| Choice | Behavior |
| --- | --- |
| `orchestra` | The lead chooses workers as needed. An automatically sized team can run up to four workers concurrently. |
| `orchestra --workers 2` | The lead names two workers on its first dispatch. |
| `--worker writer=codex --worker reviewer=agy` | List every worker and its provider at startup. The names and provider assignments persist for this run. |
| `orchestra --backend codex --solo` | The Codex lead works alone. Orchestra also disables Codex's native subagents for this session. |

Choose one of `--workers N`, a named roster, or `--solo`. Use Codex for strict solo execution. For independent test commands, one worker can run them concurrently. Assign a second worker when the work needs a separate judgment, a different provider, or an independent verification. [Worker timing and measurement scope](worker-timing.md)

For `resume`, `answer`, and `followup`, omit `--solo` and `--workers N` to use the saved team. If either option conflicts with the saved team size, Orchestra stops before it starts a provider.

## Operate a running team

Start a new run to create a new team. Use `orchestra resume` to return to an existing team and its saved provider sessions. Record the run ID from the driver terminal. In the commands below, `RUN_ID` means that printed ID. Replace sample worker names and task IDs with the ones shown by `orchestra status RUN_ID`.

| In the driver terminal | Effect |
| --- | --- |
| Type a message while workers run | Update the current assignment. The lead can revise instructions while current work continues. |
| `/next TASK` | Queue a separate assignment for the same team. The current assignment and pending decisions keep their place. |
| `/after reviewer writer` | Make the reviewer's current job depend on the writer's delivery. The dependent worker comes first. |
| `/workers` | See each worker's current task and what it is waiting for. |
| `/status` | See the open decision, failed work, or incomplete conclusion under **Needs attention**, followed by worker activity. |
| `/worker reviewer` or `/worker T2` | Follow a worker across jobs or inspect a single task. Press `q` to leave the view. |
| `/logs T2` or `/logs T2 LOG_ID` | List saved command logs for the task or read the selected log. Enable capture when starting the run. |
| `/evidence T2 --check` or `/report` | Inspect current verification evidence or read the handoff. |
| `/help` | List the in-session commands. |

At an ordinary decision prompt, enter the option number or a text answer. At the conclusion prompt, type another assignment to reuse the team. At either prompt, `/quit` leaves the saved run. To leave active work running inside tmux, detach from tmux.

If another terminal advances the run, Orchestra rejects `/lead`, `/after`, and `/next` from the old prompt. Check the current question or conclusion before you send the command again.

### Open another terminal

Use the same state directory in both terminals. With an explicit run ID, the observer can start in another working directory.

```bash
orchestra status RUN_ID
orchestra worker reviewer --run RUN_ID --watch
```

Watching `reviewer` opens its latest task and follows notices the reviewer sends or receives across subsequent tasks. Each delivery includes its task ID, for example `Delivery T2`. Use `orchestra worker T2 --run RUN_ID --watch` to follow a single task.

If a worker and a task share the name `T2`, use `@T2` for the worker and `T2` for the task. A view that follows a worker stays with that worker when a new task gets the same ID.

Both `/status` and `orchestra status RUN_ID` show **Needs attention** when the saved run calls for operator action. Answer the displayed question ID or inspect the failed task. If a peer request such as `P1` failed, the entry points to its worker task, such as `/worker T1`. From a shell, use `orchestra worker T1 --run RUN_ID`.

A reviewer waiting for a writer's delivery appears in worker activity. The scheduler starts the reviewer when its dependencies and resources are available. Reading status uses the saved snapshot and starts no model turn.

Without `--watch`, the worker command prints a snapshot. In an interactive tmux session, `/worker` opens or reuses a separate window. The worker view is read-only. Return to the driver terminal to change the assignment. Only one driver can own a run at a time. If you see `active driver`, keep using the existing driver or inspect the run with `status`. Separate runs can use the same workspace. Give concurrent editing teams separate worktrees if their edits must stay independent.

To follow a task from a script, give the observer non-interactive input.

```bash
orchestra worker T1 --run RUN_ID --watch </dev/null
```

If a teammate fails, the observer continues to show T1's activity while the driver runs. When the driver pauses for a decision, finishes, or stops, the observer prints the remaining saved activity and exits. Use `orchestra status RUN_ID` to check the task outcome.

An interrupted run can still show a task as running in its last snapshot. The observer reports `Driver stopped` for that task even if a teammate failed earlier. In an interactive terminal, the observer stays open and follows the run when you resume it. Press `q` to close the window. Inspect the snapshot before retrying. For an older driver, stop detection uses the locks visible in Linux `/proc/locks`.

### Read the first error in a long build log

The worker view shows the last 4,000 characters of a long command's output. To keep earlier diagnostics, enable capture when you start the team.

```bash
orchestra start --keep-command-logs --workers 1 'Run the build and explain the first error.'
```

If the worker view shows a saved log ID, open it in another terminal. Use the task ID from the worker view.

```bash
orchestra logs T1 --run RUN_ID
orchestra logs T1 LOG_ID --run RUN_ID
```

The first command lists command headings and log IDs, newest first. The second shows the saved output. Reading a log does not rerun the command.

Capture applies to worker commands reported by Codex and Antigravity. It stays enabled when you resume the run. Each run keeps up to 32 long command logs across all tasks. Each log holds up to 65,536 output characters. Above that limit, Orchestra keeps the beginning and end and marks the omitted middle. It can only save the output the provider supplies.

Saved logs can contain source code, paths, or credentials printed by a command. Orchestra stores them in the private run directory. The handoff report excludes the saved log files.

### Select how workers exchange information

| Need | What to ask the lead or worker to do |
| --- | --- |
| A reviewer needs the writer's completed result before checking the shared files | Declare a dependency. An executing worker can also request a recorded delivery with `use_delivery`. |
| A worker needs an answer before it can finish | Ask a named colleague with `ask_peer`. The requesting worker resumes after the reply. |
| A worker wants to flag a useful test or observation | Attach a notice for the named recipient. It arrives on that worker's next scheduled turn in the assignment. |

A dependency passes the saved delivery. The reviewer reads the files in the shared workspace. To verify the delivered version, name the files in the acceptance criterion and assign the reviewer as output verifier.

If a completed input has more than 16 KiB of evidence in UTF-8 JSON, an ordinary worker receives the summary and evidence count first. The worker can request full evidence for selected input IDs together with `read_inputs`. This uses another worker turn and counts toward the automatic turn limit. The original delivery stays available through `orchestra evidence`.

Tasks with acceptance checks, rechecks, peer replies and the turn after a `use_delivery` request receive full inputs immediately.

For `ask_peer`, Orchestra uses the colleague's latest active or completed task, even from an earlier assignment. If the colleague has only cancelled tasks, Orchestra returns the question and available evidence to the lead.

A notice does not start a turn. It can remain unread if the recipient has finished. Use the worker name to see unread notices before the worker gets a task in the current assignment. Opening the view keeps these notices unread.

If a recipient's turn fails before Orchestra saves its result, retry can deliver the same notice ID again. Use a formal dependency and an acceptance criterion for information that must affect sign-off.

For concurrent jobs, ask the lead to declare read and write access to each relevant file, directory, or shared device such as `@test-device`. The scheduler lets readers run together. It orders conflicting access within the run. These declarations guide scheduling. Filesystem access is governed by the provider sandbox and operating system. Other runs and external editors can still change files. [Resource declarations](../orchestra_core/resources.py)

## Verify a delivery

A run can contain several assignments. `T1` identifies a worker task and its delivery, `Q1` an operator decision, and `A1` an assignment conclusion. These IDs belong to one run.

On each lead turn, Orchestra includes up to 32 KiB of previews from previous assignments. It adds the most recent assignment first. If the next group of goal, conclusion, and delivery previews does not fit, Orchestra stops there. This limit leaves the current assignment, operator decisions, and explicitly requested records intact.

To check an older result, ask the lead to recall its original assignment ID, such as `A1`. The lead can then request a complete delivery by its task ID. If an older run lacks a saved conclusion, the lead can still find the deliveries. The saved history keeps its original IDs.

Workers receive the original goal, the last two goals, and the goals of their task and direct inputs. They receive all operator questions and answers for ordinary decisions. For older decisions, Orchestra can omit the option list if the answer gives the selected option in full. Decisions required by acceptance checks retain their options.

```bash
orchestra status RUN_ID --json
orchestra evidence T1 A1 Q1 --run RUN_ID
orchestra evidence T1 T2 --run RUN_ID --check
```

The second command reads history. The third compares the selected tasks' recorded checks and dependencies with the current workspace. With `--check`, supply only task IDs. Orchestra uses file digests and recorded decisions to detect stale evidence. To execute a test again, ask the lead for a recheck.

For sign-off, read the verifier's criterion, outcome, observation, and checked files. Outcomes are `pass`, `fail`, and `not_run`. Confirm that the criterion covers the behavior you need. An empty `review_issues` object can also occur when a task had no required checks. If a verified file changes, request a new delivery and a new review of that version.

For automation, a successful command exit means the inspection ran. Check `phase`, `error`, and `acceptance_status` in the status JSON. Even with `phase` equal to `done`, `acceptance_status` can be `incomplete`. A successful run can omit `acceptance_status`. Read `review_issues` in the output of `evidence --check`. Confirm that the expected verifier recorded a passing observation for each required criterion. [Evidence checks](../orchestra_core/evidence.py)

## Handle decisions and follow-up work

`--batch` returns control to the shell at an open decision or a conclusion. Use the question ID from the current status to answer the intended question.

```bash
orchestra list
orchestra status RUN_ID
orchestra answer RUN_ID Q1 'Use the compatibility behavior' --batch
orchestra followup RUN_ID 'Review the edge cases in the same implementation' --batch
```

Use `--interactive` to stay at the driver prompt for decisions and follow-ups. Send a follow-up after the current assignment has concluded and the queue is empty. During active work, use `/next` in the driver to queue it. If several teams use the directory, `orchestra resume` lets you choose interactively. In scripts, supply the run ID explicitly.

At an ordinary question, `/remember RULE` uses the rule as the answer and saves it for this workspace and the lead's provider. `/remember-project RULE` makes the preference available to every provider in the same workspace. In batch mode, use `--remember 'RULE'` or `--remember-project 'RULE'` on `orchestra answer` to save a rule separately from the answer. Ordinary answers can reach other providers participating in the current run. Keep credentials out of questions, answers, and preferences.

Orchestra can pause repeated work and present a rework decision. Read the proposed jobs and the outstanding checks. Choose **1** to stop and keep the deliveries, or **2** to allow the proposed work once. If another terminal already answered, check the new question before choosing again.

Status and evidence inspection do not consume a model turn. Provider usage during an approved turn depends on the provider and any native subagents.

## Measure provider usage

Run `orchestra usage RUN_ID` in another terminal, or enter `/usage` in the driver. For automation, use `orchestra usage RUN_ID --json`. These commands read the saved snapshot without starting a provider.

Each session shows measured calls and total recorded calls. If the counts differ, the token columns show only the measured subset. A dash or JSON `null` means unavailable. Older runs have no measurements until the next provider call. A process interruption can prevent the driver from saving a measurement.

Orchestra measures prompt bytes in UTF-8 before it sends the text to the CLI. Provider token counts can include tools and session history. Read cached input and reasoning as separate details. Do not add them to input and output. Provider reports can omit native subagents.

For [Codex thread totals](https://github.com/openai/codex/blob/rust-v0.166.0/codex-rs/exec/src/event_processor_with_jsonl_output.rs#L108-L119), Orchestra records the difference on resume. If the baseline is missing or the counters decrease, the next report establishes a new baseline. When you retry a turn left in the running state, Orchestra resets only that session's baseline. For [Antigravity](https://antigravity.google/docs/cli/headless/), Orchestra reads the final usage report once per CLI process.

## Recover an interrupted run

1. Inspect the saved run and the last worker activity.

   ```bash
   orchestra status RUN_ID
   orchestra worker T1 --run RUN_ID
   ```

2. If the worker could have changed a Git checkout, inspect its actual state from the project directory.

   ```bash
   git status --short --branch
   git diff
   git diff --cached
   git log -1 --oneline
   git show --stat HEAD
   ```

   If a commit already exists, use `git show HEAD:path/to/file` to read the complete committed file. A matching commit title is insufficient. If the task could have published an artifact, check the destination before repeating that operation.

3. If the driver exited and you have accounted for earlier effects, retry the unconfirmed turn.

   ```bash
   orchestra resume RUN_ID --retry --batch
   ```

4. Inspect the resulting task IDs, deliverables, and verification records. Use `orchestra resume RUN_ID` to return to interactive operation.

On retry, the affected worker receives a recovery note for its task or peer reply. It sees the current task revision, its saved inputs, and any checkpoint. The note asks the worker to inspect earlier effects and verify any change already present. If the worker cannot safely decide whether to repeat an action, it should report `needs_input`.

Orchestra reuses confirmed deliveries. An interrupted worker can already have written a file, created a commit, or appended a log entry. A retry can repeat those effects. If a surviving process still holds the run lock, inspect its owning terminal and wait for it to exit. Leave the lock in place. [Run ownership and storage](../orchestra_core/store.py) · [Recovery tests](../tests/test_recovery.py)

## Export a handoff

Orchestra stores run history outside the workspace by default, normally under `~/.local/state/orchestra`. It respects `XDG_STATE_HOME`. To select another location, set `ORCHESTRA_HOME` before starting and use that value in observer terminals. Choose a directory under your own account with access restricted to the intended users.

Create a private draft before sharing a report.

```bash
handoff=$(mktemp)
orchestra report RUN_ID > "$handoff"
less "$handoff"
```

The report makes workspace paths portable and masks recognized local identifiers. Review free text, commands, test output, credentials, project names, and decisions for the intended audience. Share only the reviewed content. Raw `status --json`, `evidence`, terminal transcripts, and run files can contain private instructions or session identifiers. [Report formatting](../orchestra_core/share.py)

## Troubleshooting

| What you see | What to check |
| --- | --- |
| `orchestra` is missing or shows an unexpected version | Open a new terminal after installation. Check `command -v orchestra` and `orchestra --version`. |
| No run appears in a second terminal | Check `ORCHESTRA_HOME` and the working directory. Use the printed run ID and `orchestra list`. |
| The batch command returned with an open question | Read `orchestra status RUN_ID`. Answer the displayed question ID, then inspect the next state. |
| Two named workers run one after the other | Inspect dependencies and overlapping writes with `/workers`. A verifier can start only after its required delivery. |
| An Antigravity turn reports a permission problem | Inspect the blocked action and the reported check outcome. Use a workspace and provider configuration that allow the intended operation. |
| A prior check passed, but sign-off is blocked | Run `orchestra evidence TASK_ID --run RUN_ID --check`. Inspect changed files, revised inputs, and missing observations. |
| A team closed with outstanding checks | Read the handoff and the failed criterion. Start a follow-up with the exact repair and verification you require. |

For the full option list, run `orchestra --help` or `orchestra COMMAND --help`. For installation verification and additional offline or live exercises, see the [testing guide](testing.md).
