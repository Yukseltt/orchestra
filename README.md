# orchestra

A Claude Code skill for running a large task as a master agent with parallel, role-based subagents, including leads that split their part further.

- `scripts/orch.py`: a small task board (tasks, roles, dependencies, depth, results) with limits for depth, parallelism and total tasks. Standard library only, file-locked.
- `agents/orch-*.md`: master, lead, explorer, researcher, implementer, reviewer, tester, watcher.
- `SKILL.md`: the master protocol (plan, split, dispatch a wave, collect, nest, monitor, verify).

Install: `scripts/install.sh`, then start a new session. The board lives in `.orchestra/` by default; set `ORCH_DIR=<absolute path>` (or pass `--dir`) so subagents started in other folders use the same board. Tests: `python3 -m unittest discover -s tests`.

Limits (measured, not assumed): agents can start children down to board depth 2, the level below has no Agent tool, so deeper work is dispatched in waves by the master; `--owns` prevents declared path collisions only; the token budget counts only what is recorded with `done --tokens`.

License: MIT, see [LICENSE](LICENSE).
