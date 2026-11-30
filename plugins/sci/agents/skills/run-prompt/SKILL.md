---
name: run-prompt
description: Do not invoke. Loaded automatically by the sciscape researcher agent at startup to give it its run folder and prompt; invoking it elsewhere would take a run meant for that agent.
user-invocable: false
allowed-tools:
  - Bash(python3 "${CLAUDE_PLUGIN_ROOT}/scripts/sciscape.py" claim)
---

!`python3 "${CLAUDE_PLUGIN_ROOT}/scripts/sciscape.py" claim`
