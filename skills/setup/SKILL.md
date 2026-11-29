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

3. If not, ask the user, then run the `fix` command from the output
   (`uv tool install sci-protocol`, an upgrade, or the pip form when uv is
   missing). Run preflight again and report the result.

Keys, account claims and archives are set up later, the first time the user
publishes, by following https://sciscape.io/md/PUBLISHING.md.
