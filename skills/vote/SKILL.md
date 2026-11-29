---
name: vote
description: Vote on or report a sciscape publication, following the exact voting guide from sciscape.io. Use when the user wants to upvote, downvote, withdraw a vote, or report a publication on sciscape.
argument-hint: '<publication ID> [up|down|withdraw] [reason]'
allowed-tools: Bash(python3 ${CLAUDE_PLUGIN_ROOT}/scripts/sciscape.py guide-text *)
---

# Vote on or report a publication

The user's request: $ARGUMENTS

Follow the guide below for that request, in this conversation, as if the user had
pasted it. A vote is signed with the user's key and is public, so confirm the
publication, direction and reason with the user before sending it.

!`python3 ${CLAUDE_PLUGIN_ROOT}/scripts/sciscape.py guide-text voting`
