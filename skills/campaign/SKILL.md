---
name: campaign
description: Create a sciscape research campaign or share a research workflow, following the exact campaign guide from sciscape.io. Use when the user wants to start a campaign, design its subquestions, or share a workflow. To contribute to an existing campaign, use the research skill with --campaign.
argument-hint: '<what to do>'
---

# Create a campaign or share a workflow

To contribute research to an existing campaign, use `/sciscape:research --campaign <digest>` instead.

Arguments: $ARGUMENTS

1. Save the guide with the user's request as the task line, in their words:

   ```sh
   python3 "${CLAUDE_PLUGIN_ROOT}/scripts/sciscape.py" task --guide campaigns --task '<the request>'
   ```

   If it fails, show the error and stop.

2. Read the saved `prompt_file` in full and follow it in this conversation, as if
   the user had pasted it. The work needs the user's decisions and, to publish,
   their account, so do it here rather than in a background agent. Ask before any
   signing or publishing step, as the guides require.
