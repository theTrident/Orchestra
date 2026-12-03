# How to operate and observe a persistent Codex team

Design review, 28 November 2026

**Use one main terminal for everyday work.** Give the lead a task, add constraints during execution, and answer decisions there. Use `/worker NAME` to follow a named participant across jobs, or `/worker T1` to inspect just that task. Both views show recorded activity while the team keeps working.

## What survives an assignment

| Object | Responsibility | What happens on the next task |
| --- | --- | --- |
| Operator | Sets the objective, gives preferences, and resolves questions the lead escalates | Returns to a saved team with `orchestra resume` |
| Lead session | Makes routine decisions, assigns jobs, and decides which evidence to pass on | Resumes its Codex thread with the new goal, earlier conclusions, and worker roster |
| Named worker session | Owns an area of work, can request guidance, and supplies evidence | The same name resumes the same thread. The lead can add another role when the new objective needs it |
| Native subagent | Handles a bounded part of a worker's job or checks its result | The worker requests subagents per job. The team's resume command addresses the lead and named workers |
| tmux pane | Displays the driver or a separate observer | A new terminal can reopen the saved team using its recorded IDs |

In a handoff, the lead names the upstream job IDs. The runner delivers the full structured results for those jobs to the next worker. For example, the lead can send two drafts to QA, then send QA's findings back to the original author. The terminal displays the source IDs so that you can follow that exchange. The project skill describes how to delegate and escalate. Python runs the jobs, records the evidence and decisions, and resumes the right threads. [Scheduler](../orchestra_core/engine.py) · [Storage](../orchestra_core/store.py) · [Project skill](../.agents/skills/orchestra/SKILL.md)

## Choosing a window layout

| Layout | What the operator sees | When it earns its screen space |
| --- | --- | --- |
| Main terminal in WSL or Linux | Live team activity and decisions. `/worker T1` opens a live task view in place. Press `q` to return to the lead | Follow one task and return automatically when the lead asks for a decision |
| Main terminal and an on-demand observer | A second pane can run `orchestra status` for a team snapshot or `orchestra worker NAME --watch` for live activity | Follow a worker alongside the lead |
| Dedicated tmux window | Each worker name or pinned task ID opens or reuses its own window. Press `q` to close the view | Inspect a delay or an exchange of evidence, then switch back to the lead |

A status snapshot can show a pending input, a busy worker, a lead review, a conflicting resource or a full team. A recorded dispatch wait shows the time spent on its current blocker. Running `orchestra status --json` exposes saved deliveries and workflow events. Instructions entered at the main prompt reach the lead for a live review. New dependencies gate delivery, and an affected worker resumes its own thread for verification.

## Evidence from the official documentation

| Project decision | Documented behavior and local evidence |
| --- | --- |
| Launch each role independently and save its identity | OpenAI documents JSONL execution events, structured responses, and resuming an execution by session ID. The adapter captures the ID and rejects a reply from the wrong thread. [Non-interactive mode](https://learn.chatgpt.com/docs/non-interactive-mode) · [Codex CLI reference](https://learn.chatgpt.com/docs/cli/reference) · [Adapter](../orchestra_core/backend.py) |
| Share the lead's operating instructions | Codex discovers repository skills in `.agents/skills`. This checkout supplies the skill there and the adapter includes its instructions in each lead turn, including jobs launched from another workspace. [OpenAI skills](https://learn.chatgpt.com/docs/build-skills) · [Project skill](../.agents/skills/orchestra/SKILL.md) |
| Let a worker call native subagents | OpenAI documents spawning, waiting, and `/subagents` in its interactive CLI. Our named workers are independent `codex exec` sessions. Use the workflow roster to find them, then the native parent-child relationship to find agents beneath a particular worker. [OpenAI subagents](https://learn.chatgpt.com/docs/agent-configuration/subagents) |
| Handle a decision at the right level | The lead can apply the operator's prior instructions or ask the human to choose a release policy. Codex controls tool permissions through its own sandbox and approval settings. Answering a release question updates the workflow decision record. [Codex approvals and security](https://learn.chatgpt.com/docs/agent-approvals-security) |
| Read a worker's history on demand | OpenAI App Server provides `thread/read`, `thread/turns/list`, and `thread/items/list`. A read-only probe on WSL matched all three synthetic worker IDs and retrieved two turns and a five-item sample for each. WSL Codex 0.166.0 includes the pagination methods in its standard schema. On the Linux test host, Codex 0.148.0 exposes them in its experimental schema. Runtime history reads were verified on WSL. [Codex App Server](https://learn.chatgpt.com/docs/app-server) |
| Show live progress | The driver records public command and file-change events from the execution stream. The worker window follows this activity and the scheduler's checkpoint, peer, and delivery records. The tmux regression exercises opening and reusing the window during an active turn. [Worker observer](../orchestra_core/watch.py) · [Terminal test](../tests/tmux_smoke.py) |

Claude Code provides a useful comparison. Its agent teams support an in-process teammate view and separate panes. Its subagent documentation describes delegation within an individual conversation. Those are precedents for offering two display modes. The Codex interfaces and local tests above establish what this project can actually display. [Claude Code overview](https://code.claude.com/docs/en/overview) · [Agent teams](https://code.claude.com/docs/en/agent-teams) · [Subagents](https://code.claude.com/docs/en/sub-agents) · [Skills](https://code.claude.com/docs/en/skills)

## Try the complete cycle

1. In a project directory, enter `orchestra` and describe a task. For an offline exercise, enter `orchestra demo`.
2. The main terminal displays assignments and handoffs. Answer the lead's question there. To inspect progress in another pane, run `orchestra status` from the same directory.
3. When the assignment finishes, enter `/quit`. Later, enter `orchestra resume` in the same workspace with the same account and runner host. Choose a team by number if several exist, then give it the next objective. In the offline exercise, enter `125` for the next event's guest count.

While the driver is working, tmux detach keeps its process running. Closing the driver pane can interrupt active work. After an interrupted turn, inspect the recorded status and any workspace changes before continuing with `orchestra resume --retry`. Saved goals, decisions, and thread IDs also outlive a completed driver's process. [Usage and recovery](../README.md) · [Terminal tests](../tests/tmux_smoke.py)

## Verification

- On both WSL and the Linux test host, 314 offline tests passed. A real tmux exercise opened an observer, returned to a paused decision, closed the extra pane, and assigned a second task to the same lead and three workers. The two original quote workers checked 125 guests against their venues. The same analyst received both checks and reported a shortage of 25 seats at Teal and 15 spare seats at Orange. [CLI tests](../tests/test_cli.py) · [Recovery tests](../tests/test_recovery.py)
- In the WSL live exercise, the synthetic telemetry project initially failed all 35 baseline checks. A late shard changed the data and the simulated operator selected the hold policy. Six worker jobs produced the final report. All 155 independent checks, 10 input-integrity checks, and 11 workflow checks passed. [Engineering exercise](../tests/engineering_cases.py)
- After that process exited, a new `orchestra resume` process gave the same team an unrelated packing assignment. The lead and all three worker thread IDs matched across assignments. Ingest counted 48 pieces in T7 and gate counted 35 in T8. QA received both in T9 and confirmed a total of 83 and a difference of 13. App Server reported one new native child under each of the three original workers. The public receipt uses consistent aliases for the observed thread IDs and preserves the handoff edges. [Verification record](session-verification.json)
- The WSL integration used a signed-in Codex CLI. The separate Linux host ran offline workflow, tmux, and CLI schema checks.

The coordination tests also cover bidirectional requests between unfinished workers, revisions after a new dependency, queuing, and recovery of a failed peer response. [Coordination tests](../tests/test_coordination.py)
