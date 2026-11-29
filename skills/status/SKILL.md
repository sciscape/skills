---
name: status
description: Show the state of sciscape research runs started by the sciscape plugin, with each draft's title, sci check result and reviews. Use when the user asks how their sciscape agents or runs are doing.
argument-hint: '[--root DIR]'
---

# sciscape run status

Run from the user's project directory:

```sh
python3 "${CLAUDE_PLUGIN_ROOT}/scripts/sciscape.py" status $ARGUMENTS
```

Show the runs as a short table: run, kind, state, draft title, `sci check`
result (with error and warning counts), and review verdicts if any. States:
`working` (no draft yet), `draft` (a draft exists), `reviewed` (a review report
exists). Mention which agents from this conversation are still running, if you
know. Do not open or change any draft unless the user asks.
