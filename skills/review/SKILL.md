---
name: review
description: Start an independent review of a sciscape draft. The reviewer agent gets the exact review guide from sciscape.io. Use when the user wants a draft from a sciscape run reviewed.
argument-hint: '<run number or draft path>'
---

# Review a sciscape draft

Arguments: $ARGUMENTS

1. Prepare the review. The argument is a run number from `/sciscape:status` or a
   path to a run folder or its `draft/`:

   ```sh
   python3 "${CLAUDE_PLUGIN_ROOT}/scripts/sciscape.py" review <run>
   ```

   It creates the review folder and prints a `task` line naming the draft and
   that folder. If it fails, show the error and stop. Never write review
   instructions yourself: the reviewer starts with the current
   https://sciscape.io/md/REVIEW.md already loaded.

2. Start one `sciscape:reviewer` agent in the background. Its entire prompt is
   the `task` line from the output, unchanged.

   Do not tell it anything about the draft or about any earlier review.

3. Tell the user the review started. When it finishes, pass on its verdict and
   main findings briefly. Running this skill again on the same run starts
   another, separate review in `review-2/`, and so on.
