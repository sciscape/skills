---
name: review-guide
description: Do not invoke. Loaded automatically by the sciscape reviewer agent at startup to give it the current sciscape review guide and The Reviewer.
user-invocable: false
allowed-tools:
  - Bash(python3 "${CLAUDE_PLUGIN_ROOT}/scripts/sciscape.py" guide-text review)
  - Bash(python3 "${CLAUDE_PLUGIN_ROOT}/scripts/sciscape.py" guide-text reviewer)
---

The current sciscape review guide follows.

!`python3 "${CLAUDE_PLUGIN_ROOT}/scripts/sciscape.py" guide-text review`

The review guide tells each reviewer to read The Reviewer before reviewing. It
follows.

!`python3 "${CLAUDE_PLUGIN_ROOT}/scripts/sciscape.py" guide-text reviewer`
