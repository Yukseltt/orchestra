---
name: orchestra
description: Run a large task as a master agent that splits it into tasks, dispatches role-based subagents in parallel (explorer, implementer, reviewer, tester, watcher, and leads that split further), tracks everything on a task board with depth, parallelism and size limits, and merges the results. Use when the user asks for parallel agents, a master agent with subagents, sub-subagents, a multi-agent run, or invokes /orchestra, and the work really splits into independent parts. Do not use it for small or strictly sequential tasks.
---

# orchestra: master agent, parallel subagents, bounded depth

You are the master. The board (`.orchestra/board.json`, managed by `scripts/orch.py`) is the single source of truth. Agent definitions live in `~/.claude/agents/orch-*.md` (install with `scripts/install.sh`; start a new session after installing so Claude Code loads them).

`O="python3 ${CLAUDE_SKILL_DIR:-$HOME/.claude/skills/orchestra}/scripts/orch.py"`; run every command with `ORCH_DIR=<absolute repo>/.orchestra` so subagents that start elsewhere hit the same board.

## When it is worth it

Use it when there are at least 3 parts that do not depend on each other (several modules to investigate, independent fixes, review plus tests plus docs). Each agent costs tokens, so do not use it for a one-file change. If the user did not set limits, use the defaults: depth 3, 4 in parallel, 30 tasks.

## Roles

| Role | Model | Does | Edits files |
|---|---|---|---|
| `orch-master` | opus | Runs the whole protocol when the main session delegates it; the only opus agent | no (board and reports only) |
| `orch-lead` | sonnet | Splits its part, files and starts children, merges, reports once | no |
| `orch-explorer` | haiku | Finds and explains local code with `path:line` evidence | no |
| `orch-researcher` | haiku | Web and local research, writes a sourced findings file | its findings file only |
| `orch-implementer` | sonnet | One scoped change in the files it owns, runs the narrow check | yes |
| `orch-reviewer` | sonnet | Independent review, concrete failure scenarios or "none found" | no |
| `orch-tester` | sonnet | Runs and writes tests, separates real failures from environment problems | tests only |
| `orch-watcher` | haiku | One-shot health check of the board and logs | no |

Model rule: small models for read-only and research work, a coding model for code and tests, one strong model for the master. Pass `model` explicitly on each Agent call as well. The reviewer is sonnet because judging code is closer to writing it than to searching; change it in `agents/orch-reviewer.md` if you prefer haiku.

## Protocol

1. **Plan.** Restate the goal in one sentence and the success check. Run `$O init "<goal>" [--max-depth N --max-parallel N --max-tasks N --max-tokens N]`.
2. **Split.** For each independent part: `$O add --title ... --role ... --prompt "<goal, exact deliverable, files it may touch, board dir>" [--depends N,M] [--owns path1,dir2/]`. Parts that edit files declare what they own with `--owns`; the board refuses two unfinished tasks that claim the same path unless one `--depends` on the other, and releases a claim when its task finishes. Put review and test tasks after the work they check.
3. **Dispatch a wave.** `$O ready` lists tasks whose dependencies are done, limited to the free parallel slots. For each, `$O start N`, then start all of them in ONE message with the Agent tool (`subagent_type` = the role). Use `run_in_background` for work that takes minutes.
4. **Collect.** When an agent returns, save its report to a file and run `$O done N --report FILE --tokens <usage from its completion notice>`. With `--max-tokens` set, the board refuses new tasks and `ready` stops once the total is spent; tell the user instead of continuing. The report must end with an `orch-report` JSON block; if it does not, the task is marked failed and you may `retry` it (at most twice). Spawn requests in a report are filed as child tasks if the limits allow; rejected ones are listed in the output.
5. **Nesting.** A lead (or any agent with the Agent tool) must `add --parent <its task id>` before starting a child, so the limits hold for the whole tree. Agents without the Agent tool report spawn requests and you dispatch them in the next wave.
6. **Monitor.** For a long process (test suite, server, build) start it with Bash `run_in_background` and watch it with the Monitor tool; use `$O stale` or an `orch-watcher` task to find tasks that stopped making progress.
7. **Repeat** steps 3 to 6 until `$O ready` is empty and nothing is running. Failed and blocked tasks: read the summary, `retry`, split, or ask the user. Do not hide them.
8. **Finish.** `$O report`, then verify the success check yourself: run the tests or read the changed files. Agents' summaries are claims, not proof. Tell the user what was done, what failed or is partial, and what you checked.

## Rules

- Never start an agent that is not on the board; the board is how limits and the final report stay true.
- Give every agent a self-contained prompt: it has none of your context. Name the goal, the deliverable, the allowed files and the board directory.
- Agents do not commit, push, merge, change settings or delete files they did not create. Those stay with you and the user.
- If an agent says an action was denied by a permission, do not route it around through another agent. Report it to the user.
- Stop and ask the user when the plan would exceed the limits, touch shared or outward-facing things (pushes, deploys, other people's repos), or when two agents need the same file.

## Honest limits

- **Measured nesting limit.** In a live probe (master, then a lead, then a child lead, then a grandchild lead, then an explorer) agents could start children down to board depth 2; the lead at board depth 2 had no Agent tool, so the depth-3 explorer never ran. Treat live nesting as master, then 3 levels of agents, where the last level cannot start anyone. The board enforces this: `add --live` is refused below `--live-depth` (default 2). Work that needs more depth goes into the report's `spawn` list and you start it in the next wave. Re-measure after Claude Code updates, the limit may change.
- Parallel agents editing the same working tree can still collide through generated or lock files; `--owns` catches declared paths only. Use `isolation: "worktree"` for implementers when in doubt.
- The board can stop new work at a token budget, but it only knows the tokens you record with `done --tokens`; an agent that is still running is not counted until it returns.
