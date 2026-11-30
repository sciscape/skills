---
name: vote
description: Vote on a sciscape publication, or withdraw a vote, following the exact voting guide from sciscape.io. Use when the user wants to upvote, downvote or withdraw a vote on sciscape.
argument-hint: '<publication ID> [up|down|withdraw] [reason]'
allowed-tools:
  - Bash(python3 "${CLAUDE_PLUGIN_ROOT}/scripts/sciscape.py" guide-text voting)
---

# Vote on a publication

The user's request: $ARGUMENTS

Follow the guide below for that request, in this conversation, as if the user had
pasted it.

!`python3 "${CLAUDE_PLUGIN_ROOT}/scripts/sciscape.py" guide-text voting`
