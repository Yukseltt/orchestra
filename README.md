# orchestra

A Claude Code skill for running a large task as a master agent with parallel, role-based subagents, including leads that split their part further.

- `scripts/orch.py`: a small task board (tasks, roles, dependencies, depth, results) with limits for depth, parallelism and total tasks. Standard library only, file-locked.
- `agents/orch-*.md`: lead, explorer, implementer, reviewer, tester, watcher.
- `SKILL.md`: the master protocol (plan, split, dispatch a wave, collect, nest, monitor, verify).

Install: `scripts/install.sh`, then start a new session. Tests: `python3 -m unittest discover -s tests`.

Limits: the board counts tasks and depth, not tokens; nested starting depends on the agent having the Agent tool; parallel editors should use disjoint paths.
