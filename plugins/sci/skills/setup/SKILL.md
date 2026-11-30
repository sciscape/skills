---
name: setup
description: Install or upgrade the sci CLI that sciscape research needs. Use when the user asks to set up sciscape or SCI, or when sci is missing.
---

# Set up the sci CLI

1. Run:

   ```sh
   python3 "${CLAUDE_PLUGIN_ROOT}/scripts/sciscape.py" preflight
   ```

2. If `ok` is true, report the installed version and stop.

3. Otherwise tell the user the `problem`. If there is a `fix` command, ask before
   running it, follow any `after_fix` note, and run preflight again. If there is
   only `help`, pass it on. If the user declines, stop.

Keys, account claims and archives are set up later, the first time the user
publishes, by following https://sciscape.io/md/PUBLISHING.md.
