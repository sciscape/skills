---
name: review
description: Start an independent review of a sciscape draft. The reviewer agent starts with the exact review guide and The Reviewer from sciscape.io. Use when the user wants a draft from a sciscape run reviewed.
argument-hint: '<run number or draft path>'
allowed-tools:
  - Bash(pwd)
---

# Review a sciscape draft

Arguments: $ARGUMENTS

Project folder: !`pwd`

1. **Pick the draft.** The argument is a run number from `/sci:status` or a
   path to a run folder or its `draft/`. With no argument, run `/sci:status`
   and ask the user which run to review. If that run's research agent from this
   conversation is still working, say so and ask before reviewing a draft that may
   still change.

2. **Prepare the review:**

   ```sh
   python3 "${CLAUDE_PLUGIN_ROOT}/scripts/sciscape.py" review <run> --root "<project folder>/sci-runs"
   ```

   It makes a new review folder and returns a one-line `task` naming the draft and
   that folder. If it fails, show the error and stop. Never write review
   instructions yourself.

3. **Start one `sci:reviewer` agent** in the background. Its entire prompt is
   the `task` line from the output, unchanged. The agent loads the current
   https://sciscape.io/md/REVIEW.md and https://sciscape.io/md/REVIEWER.md on
   its own when it starts. Do not tell it
   anything about the draft or about any earlier review.

4. Tell the user the review started. When it finishes, pass on its verdict and main
   findings briefly. Running this skill again on the same run starts another,
   separate review in a new folder.
