# Orchestra

Orchestra lets you run a team of Codex and Google Antigravity CLI sessions from one terminal. Give an assignment to the lead. The lead can do the work, delegate it to workers, or ask you for a decision. Each worker keeps its own session and can call its provider's native subagents. You can reuse the team for the next assignment.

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

When one worker needs another worker's result, the lead declares a dependency. In this example, the test worker receives the build worker's delivery before it checks the artifact.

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
        L->>R: Assign the build worker to deliver the changed artifact
        R->>B: Recheck the producer job
        B-->>R: Deliver the current version
        R->>T: Verify that delivery
    end
```

## Get started

With Python 3.10 or later installed, run the installer from the Orchestra checkout.

```bash
./install
```

The installer links the checkout to `~/.local/bin/orchestra`. The previous command name, `codex-work`, remains available for existing scripts and saved runs. Keep the checkout in place. If the command directory is missing from your Bash or Zsh path, the installer adds it for new terminals. You can also run `./orchestra` directly from the checkout.

From your project directory, start Orchestra and enter your task at the prompt. By default, the lead and workers use your local Codex sign-in.

```bash
orchestra
```

If you want the whole team to use Antigravity, sign in to its CLI (`agy`) on the same machine.

```bash
orchestra --backend agy
```

You can also select Antigravity with `/backend agy` at the initial prompt. For a two-worker Antigravity team in batch mode, use `orchestra start --backend agy --workers 2 --batch 'YOUR TASK'`.

### Use Codex to write and Antigravity to review

Sign in to both CLIs on the machine that runs Orchestra. From your project directory, start a team with a Codex lead, a Codex writer, and an Antigravity reviewer.

```bash
orchestra start --backend codex --worker writer=codex --worker reviewer=agy \
  'Assign writer to fix the failing test. After writer delivers the fix, have reviewer inspect the diff and rerun the test.'
```

`--backend` selects the lead's provider. With `--worker NAME=BACKEND`, list every worker once, including workers that use the lead's provider. This fixes the worker names and providers for the run. You can also pass these options to `orchestra` and enter the assignment at the prompt. To see each worker's provider, run `orchestra status`.

### Work with the team

At **Lead**, type an update even while workers are running. `Saved` confirms receipt, and `Review` and `Adjusted` show the lead handling it. Under **Team activity**, `Working` names the worker and its inputs, and `Received` marks a delivery. Under **Your decision**, enter an option number or answer in your own words. After **Lead conclusion**, type another task for the same team.

By default, the lead chooses how many workers to use. For a short walkthrough, it can read the checkout and answer in one turn. To let a Codex lead work alone, use `orchestra --solo` or enter `/solo` at the initial prompt. You can still answer questions and resume the lead for a follow-up.

To specify only the worker count, use `orchestra --workers 3` or enter `/workers 3`. The lead names three workers on its first dispatch. Their dependencies and resource claims determine which workers can run together.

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

In a split tmux pane, prompts wrap to the available width and short windows use tighter spacing. Earlier activity stays in scrollback, and commands in the conclusion keep their spacing for copying. Set `NO_COLOR=1` to turn off colors and the elapsed-time footer. The terminal still displays new activity.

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

Use `orchestra usage RUN_ID` or `/usage` to inspect recorded calls, token counts and prompt sizes for each session. See [Measure provider usage](docs/user-manual.md#measure-provider-usage) for incomplete reports and JSON output.

## Workspaces and sessions

```bash
orchestra start 'Review the sample in this directory and report your findings' \
  --workspace /path/to/sample --sandbox read-only
```

All sessions share the directory you specify with `--workspace`. The default is the directory where you start Orchestra. Codex sessions inherit the local Codex sandbox settings. If every session uses Codex, you can request write access with `--sandbox workspace-write`. Orchestra looks for `codex` on `PATH`. To select a specific executable, set `ORCHESTRA_CODEX_BIN`. Each provider uses the sign-in and workspace access available on that machine.

Orchestra identifies the workspace as `.` in prompts to both providers. File resources in assignments and recalled tasks use paths relative to that directory. Task text and previously recorded evidence are passed through as written. The CLI runs in the actual workspace and can see its path through its own environment or tools.

Each run has one lead session. Orchestra identifies a Codex session by its thread ID and an Antigravity session by its conversation ID. Teams with automatic sizing can run up to four workers concurrently. A job can declare a dependency in the first dispatch or request one during execution. If a check needs to run again, the earlier delivery stays in the run history.

| What the worker needs | How to communicate |
| --- | --- |
| Share a finding and continue working | Attach a notice to an ordinary reply. For example, the writer can tell the reviewer which test reproduces a failure. |
| Get an answer to a new question | Use `ask_peer`. The scheduler resumes the worker that asked once its colleague replies. |
| Use a colleague's completed result | Use `use_delivery`. The scheduler supplies the recorded delivery as a task input when it becomes available. |

A notice goes to one named worker on its next scheduled turn in the same assignment. If that worker has no further turn, the notice stays unread. Sending the same text to the same worker again from the same task revision keeps the original notice ID.

Use `/worker NAME` to inspect notices. Orchestra marks a notice as received when it saves the recipient's successful turn. If that turn fails before confirmation, a retry can include the same notice ID. A notice supplies context. Required checks still use the task's acceptance criteria.

For parallel work, the lead declares the files, directories or named resources (such as `@test-device`) that each worker reads or writes. The scheduler allows concurrent readers and makes a writer wait for conflicting access within the same team. Acceptance files automatically count as reads. Separate teams and tools launched outside Orchestra can still change those files.

For verifiable work, the lead can name required checks and the files or operator decisions they cover. The worker supplies the method, observation and outcome. Orchestra records SHA-256 digests of relevant regular files and verifies the recorded inputs before the lead concludes. A revised upstream delivery can invalidate downstream evidence even if its original observation was accurate. The lead can request a recheck, ask you for a decision, or close the assignment with outstanding checks listed explicitly.

For a build-and-test handoff, ask one worker to edit the files and another to verify the delivered version. In the same dispatch, the lead declares the output checks on the writer's job. The verifier's job depends on the writer and lists the writer in `verify_outputs_of`. Orchestra records the file digests and decisions at delivery. It checks that the verifier examined that version. On a recheck, explicit reads and an empty write list let other workers read the same files concurrently.

On subsequent assignments, the lead receives up to 32 KiB of previews from recent assignments. The lead can request older records by ID. Workers can request large evidence arrays from their assigned inputs. Workers with acceptance checks receive the full evidence immediately. You can inspect the saved records from the shell.

```bash
orchestra evidence T1 A1 Q1
orchestra evidence T1 --check
```

`T1` identifies a completed worker delivery, `A1` the first assignment's conclusion, and `Q1` an operator question and its recorded answer. The first command reads saved history. The second also checks the delivery's declared scope against the current workspace. A job with no declared checks has no recorded verification coverage.

One tmux pane can drive the whole team. For a separate read-only view, open a second pane in the same directory and run `orchestra status`. It shows the session IDs, which jobs supplied each delivery, and any pending decision. Use `orchestra status --json` for the full worker instructions, evidence, and event history. Detach from tmux to leave a running driver active. Once the task is complete, the saved team can be reopened in a different terminal.

The design review compares window layouts, describes session ownership, and records the Codex history APIs tested on the two hosts. [Session and window design review](docs/session-design.md)

DeepSeek Harness's Super-agent prototype keeps a main routing session, records worker reports by work item, and gives questions for a person more visibility than routine progress. Orchestra uses a similar distinction in the terminal. `/worker` and `/evidence` read the run record, while a numbered question asks the operator for a decision. The prototype also gives each work item a directory. Orchestra's workers share the selected workspace and coordinate declared access to files and devices. [Super-agent execution](https://github.com/deepseek-ai/dsh-superagent-prototype/blob/main/docs/003-execution.md) · [Super-agent architecture diagrams](https://github.com/deepseek-ai/dsh-superagent-prototype/blob/main/docs/007-architecture.md)

The design draws on Claude Code's agent teams and subagents. The project skill guides delegation and operator decisions. The Python runner schedules concurrent jobs, passes deliveries to dependent workers, and resumes provider sessions. tmux displays the interaction. [Agent teams](https://code.claude.com/docs/en/agent-teams) · [Subagents](https://code.claude.com/docs/en/sub-agents) · [Skills](https://code.claude.com/docs/en/skills)

## Answer a question or resume a run

`orchestra` starts a new team. To continue with a saved team, run `orchestra resume` in the same project directory. If the team is waiting for a decision, Orchestra shows the open question. If the assignment is complete, interactive mode prompts for the next assignment.

When the lead or a worker takes another turn, Orchestra uses that session's saved provider and ID. For example, a returning Antigravity reviewer receives the new input in its original conversation. With automatic team sizing, the lead can add a worker for a new role. Earlier jobs keep their IDs, and the run history retains earlier conclusions.

When the directory has several teams, interactive `resume` lists them by number, with unfinished work first. Press Enter for the first team or choose an older one. `status` shows unfinished runs, or the most recently updated completed run if there are none. It lists all matches on a tie.

The launcher prints a run ID. Use it to select the same team from another directory or from a script. If several runs match, both a JSON query and a batch resume require the ID.

For the offline venue demo, replace `RUN_ID` with the ID printed by `orchestra demo --batch`. The first question is `Q1`. Option `2` selects capacity. After that assignment finishes, the demo accepts a guest count for the next one.

```bash
orchestra list
orchestra status RUN_ID --json
orchestra answer RUN_ID Q1 2 --batch
orchestra followup RUN_ID 125 --batch
```

The question ID ties your answer to the open question. At a decision prompt, `/remember RULE` uses the same text as your answer and your saved preference. In a script, supply the answer and the preference separately.

| Scope | At the decision prompt | Option after `orchestra answer RUN_ID QUESTION_ID 'ANSWER'` |
| --- | --- | --- |
| Sessions that use the lead's provider in this workspace | `/remember RULE` | `--remember 'RULE'` |
| Sessions that use any provider in this workspace | `/remember-project RULE` | `--remember-project 'RULE'` |

For example, if the lead uses Codex, a Codex writer receives its saved provider preferences. To give an Antigravity reviewer the same rule, save it as a project preference. At a rework decision, choose whether to stop or continue once. Orchestra accepts preferences at ordinary decision prompts.

`--batch` returns to the shell when the run needs a decision or the assignment finishes. Keep the runner active while work is underway. You can detach from tmux and reattach later.

Orchestra saves session IDs, dependencies, deliveries, decisions, and events in the state directory. New installations use `~/.local/state/orchestra` by default and respect `XDG_STATE_HOME`. To choose a state directory, set `ORCHESTRA_HOME`. Existing installations can resume earlier teams. Orchestra stores teams created with `--worker` under `named-teams/`. Antigravity teams created without an explicit roster use `antigravity/`.

If a run stops early, inspect it with `orchestra status RUN_ID`.

| Condition | What to do |
| --- | --- |
| An open question | Use `orchestra resume RUN_ID` to answer interactively. In a script, use `orchestra answer RUN_ID QUESTION_ID 'ANSWER' --batch`. |
| An interrupted or failed turn | Inspect the workspace for changes the turn already made. To retry unconfirmed turns, run `orchestra resume RUN_ID --retry`. Orchestra reuses confirmed deliveries. |
| An active driver | Use `orchestra status RUN_ID` to inspect progress. To send instructions, return to the terminal running that driver. |

When the terminal disconnects, the driver terminates its active processes. If the driver is forcibly killed, a surviving execution process holds the run lock until it exits. If one run has a damaged state file, `list` identifies the affected run and other runs can continue.

## Verify your installation

From your project directory, check the installed version and run the offline demo in batch mode.

```bash
orchestra --version
orchestra demo --batch
```

The demo prints a run ID and returns to the shell at the first venue question. To finish the demo, answer that question using the printed ID. [Batch example](#answer-a-question-or-resume-a-run)

From the **Orchestra checkout**, run its test suite.

```bash
python3 -m unittest discover -s tests -q
```

The demo runs offline. The test guide covers the offline suite, the tmux interface, and multi-stage engineering scenarios for a signed-in provider. [Testing guide](docs/testing.md)

## Repository layout

- The [project skill](.agents/skills/orchestra/SKILL.md) guides delegation and operator decisions.
- The [scheduler](orchestra_core/engine.py) manages dependencies, concurrent execution, and recovery.
- The [runtime](orchestra_core/) contains the scheduler, evidence checks, state store and both provider adapters.
- The [test suite](tests/) includes local fixtures and live scenarios. The [design notes](docs/) cover architecture, tests and measurements.

## Antigravity and saved handoffs

To select a specific Antigravity executable, set `ORCHESTRA_AGY_BIN`. Otherwise, the adapter uses the installed `agy` command. It sends the expected response schema to the CLI and records the conversation ID. On the next turn, it resumes that conversation. When the CLI reports tool activity or native subagent IDs, the worker view displays them. [Google Antigravity headless interface](https://antigravity.google/docs/cli/headless/)

If the lead or any worker uses Antigravity, omit `--sandbox`. Orchestra requests Antigravity's native terminal sandbox. If you specify a Codex sandbox level for that team, Orchestra rejects the command before it starts a session. Antigravity CLI 1.5.22 cannot enforce Orchestra's strict `--solo` setting. For strict solo execution, use a Codex lead. [Google Antigravity CLI permissions](https://antigravity.google/docs/cli-permissions)

Run the provider tests from the Orchestra checkout. If you are signed in to Antigravity, run `python3 tests/test_agy_workflow.py --live` to test an Antigravity team. The shipping exercise checks a handoff, an operator decision, and session reuse after a late delivery. One worker calls a native subagent. To test a Codex writer and an Antigravity reviewer offline, run `python3 -B tests/test_worker_backends.py`. That test runs both adapters with simulated CLI executables. [Testing guide](docs/testing.md)

For a public issue or discussion, start with `orchestra report`. Its Markdown uses workspace-relative file references and masks recognized machine paths and local endpoints. Review the report for confidential project names, credentials and operator-provided text before sharing. `status --json`, `evidence`, terminal transcripts and the run directory contain local diagnostic data. New run directories include a Git ignore file to keep them out of an ordinary `git add`.

The handoff report draws on a file-based coordination workflow that separates assignments, worker reports and operator decisions. `orchestra report [RUN_ID]` generates one Markdown document from the saved state. It links task IDs to their inputs and replacements, preserves the evidence from earlier deliveries, and puts the latest assignment first. It works on first-version runs and during active work. For parallel edits the lead asks workers to own distinct components and name the checks behind their deliveries.

## License

Orchestra is distributed under the [MIT License](LICENSE).
