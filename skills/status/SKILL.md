---
name: status
description: Show the state of sciscape research runs started by the sciscape plugin, with each draft's title, sci check result and reviews. Use when the user asks how their sciscape agents or runs are doing.
argument-hint: '[--no-check]'
allowed-tools:
  - Bash(pwd)
---

# sciscape run status

Project folder: !`pwd`

Run this, adding `--no-check` only if the user asked for it (ignore any other
arguments: $ARGUMENTS):

```sh
python3 "${CLAUDE_PLUGIN_ROOT}/scripts/sciscape.py" status --root "<project folder>/sci-runs"
```

Show the runs as a short table: run, state, draft title, `sci check` result (with
error and warning counts), and review verdicts if any. The states are:

- `starting`: waiting for its agent to pick it up
- `not started`: its agent never picked it up
- `working`: an agent has it and there is no draft yet
- `draft`: a draft exists
- `reviewed`: a review report exists

Mention which agents from this conversation are still running, if you know. Do not
open or change any draft unless the user asks.
