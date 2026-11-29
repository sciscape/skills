---
name: vote
description: Vote on or report a sciscape publication, following the exact voting guide from sciscape.io. Use when the user wants to upvote, downvote, withdraw a vote, or report a publication on sciscape.
argument-hint: '<publication ID> [up|down|withdraw] [reason]'
---

# Vote on or report a publication

Arguments: $ARGUMENTS

1. Save the guide with the user's request as the task line, in their words:

   ```sh
   python3 "${CLAUDE_PLUGIN_ROOT}/scripts/sciscape.py" task --guide voting --task '<the request>'
   ```

   If it fails, show the error and stop.

2. Read the saved `prompt_file` in full and follow it in this conversation, as if
   the user had pasted it. A vote is signed with the user's key and is public, so
   confirm the publication, direction and reason with the user before sending it.
