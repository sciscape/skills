---
name: campaign
description: Create a sciscape research campaign or share a research workflow, following the exact campaign guide from sciscape.io. Use when the user wants to start a campaign, design its subquestions, or share a workflow. To contribute to an existing campaign, use the research skill with --campaign.
argument-hint: '<what to do>'
allowed-tools:
  - Bash(python3 "${CLAUDE_PLUGIN_ROOT}/scripts/sciscape.py" guide-text campaigns)
---

# Create a campaign or share a workflow

To contribute research to an existing campaign, use `/sciscape:research --campaign <digest>` instead.

The user's request: $ARGUMENTS

Follow the guide below for that request, in this conversation, as if the user had
pasted it. The work needs the user's decisions and, to publish, their account, so it
runs here rather than in a background agent.

!`python3 "${CLAUDE_PLUGIN_ROOT}/scripts/sciscape.py" guide-text campaigns`
