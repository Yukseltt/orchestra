#!/bin/sh
# Links the skill and the agent definitions into ~/.claude. Existing different files are never overwritten.
set -eu
here="$(cd "$(dirname "$0")/.." && pwd)"
mkdir -p "$HOME/.claude/skills" "$HOME/.claude/agents"
link() {
  if [ -e "$2" ] || [ -L "$2" ]; then
    if [ "$(readlink "$2" 2>/dev/null || true)" = "$1" ]; then echo "ok      $2"; else echo "SKIPPED $2 exists and points elsewhere"; fi
  else
    ln -s "$1" "$2"; echo "linked  $2"
  fi
}
link "$here" "$HOME/.claude/skills/orchestra"
for f in "$here"/agents/orch-*.md; do link "$f" "$HOME/.claude/agents/$(basename "$f")"; done
echo "Start a new Claude Code session so the agents are loaded."
