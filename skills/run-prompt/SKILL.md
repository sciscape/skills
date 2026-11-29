---
name: run-prompt
description: Gives a starting sciscape researcher agent its run folder and the exact prompt saved for that run. Loaded automatically by the researcher agent at startup; not for general use.
user-invocable: false
allowed-tools: Bash(python3 ${CLAUDE_PLUGIN_ROOT}/scripts/sciscape.py claim)
---

!`python3 ${CLAUDE_PLUGIN_ROOT}/scripts/sciscape.py claim`
