---
name: leftover
description: Set up and manage automatic leftover-usage research runs before Claude Code 5-hour or 7-day resets. Use when the user wants to direct unused quota to sciscape campaigns, fields, research questions, or custom projects, or check, pause, or edit their leftover-usage schedule.
argument-hint: '[status|pause|resume|run|uninstall]'
---

# Direct leftover usage to sciscape research

Help the user configure a zero-token local watcher that checks their Claude Code
usage before 5-hour or 7-day resets and dispatches leftover quota to sciscape
campaigns, scientific fields, standalone research questions, or custom projects.

Arguments: $ARGUMENTS

Scripts live in `${CLAUDE_PLUGIN_ROOT}/scripts/`. Read
`references/config-schema.md` alongside this skill when you need full details on
config fields.

## Quick routing

Determine what the user wants:
- **First-time setup** (no `~/.config/sci-leftover/config.json` yet, or user asks
  to set up): follow **Setup workflow** below.
- **`status`** (or check usage): run:
  ```sh
  python3 "${CLAUDE_PLUGIN_ROOT}/scripts/leftover_usage.py" --pretty
  python3 "${CLAUDE_PLUGIN_ROOT}/scripts/leftover_schedule.py" status
  ```
- **Add / edit targets**: update `targets` in `~/.config/sci-leftover/config.json`
  and run `python3 "${CLAUDE_PLUGIN_ROOT}/scripts/leftover_dispatch.py" --dry-run --force`
  to verify.
- **`pause` / `resume`**: set `"enabled": false` or `true` in
  `~/.config/sci-leftover/config.json`.
- **`run`**: run
  `python3 "${CLAUDE_PLUGIN_ROOT}/scripts/leftover_dispatch.py" --force` (or
  `--dry-run --force` first).
- **`uninstall`**: run
  `python3 "${CLAUDE_PLUGIN_ROOT}/scripts/leftover_schedule.py" uninstall`.

## Setup workflow

### 1. Inspect existing setup

Check silently before asking unnecessary questions:
- Does `~/.config/sci-leftover/config.json` already exist?
- Run `python3 "${CLAUDE_PLUGIN_ROOT}/scripts/sciscape.py" preflight` to check
  whether `sci` and a signing key are set up.
- Is `gh` or `hf` authenticated for hosting a public archive?
- Does `python3 "${CLAUDE_PLUGIN_ROOT}/scripts/leftover_usage.py" --pretty`
  already see usage data?

### 2. Choose targets (campaigns, fields, questions, or custom projects)

Ask the user what they want leftover usage to work on. Offer concrete options:
- **Sciscape campaigns**: fetch live fields and campaigns from
  `https://sciscape.io/api/campaigns` (or
  `https://sciscape.io/api/campaigns?field=<slug>`) and show a short list of
  matches for their interests.
- **Sciscape field**: automatically pick an active campaign in a field slug
  (for example `neuroscience`, `machine-learning`, `astronomy`).
- **Own research question**: investigate and publish a standalone sciscape paper.
- **Custom local project**: run a custom prompt in a local directory (for
  example benchmarks, bug triage, or documentation).

Users can add multiple targets in `round_robin` or `priority` order.

### 3. Configure reset thresholds

Propose sensible defaults and let the user adjust:
- **5-hour window**: trigger when `<= 90 min` before reset and usage `<= 75%`
  (soft headroom ceiling `92%`).
- **7-day window**: trigger when `<= 12 hours` (`720 min`) before reset and
  usage `<= 85%` (soft headroom ceiling `95%`).
- **Idle & cooldown guards**: only start when Claude Code has been idle for
  `>= 15 min` and at least `45 min` have passed since the last leftover run.

### 4. Configure publishing (default: auto-publish)

Explain that leftover runs default to **publishing automatically to sciscape**
once a finding passes `sci license`, `sci check`, and `sci verify`, with
automatic fallback to a saved local draft if any credential or archive is
missing.

- If `sci`, signing key, account claim, and public archive are already set up,
  record `sciscape.publish.account` (for example `github <handle>`) and
  `sciscape.publish.archive` (for example `https://github.com/<handle>/sci-archive`)
  in the config and confirm the user authorizes autonomous publishing for
  leftover runs.
- If they have not set up SCI publishing yet, offer to walk them through
  `https://sciscape.io/md/PUBLISHING.md` now, or keep `mode: "auto"` with
  `fallback_to_draft: true` so runs still produce verified drafts until they
  finish identity setup.
- If they prefer to review every paper manually before publishing, set
  `sciscape.publish.mode` to `"draft_only"` (globally or per target).

### 5. Write config and install zero-token polling

1. Write `~/.config/sci-leftover/config.json` (using `templates/config.example.json`
   alongside this skill as the base).
2. Wire up the `statusLine` usage-cache hook so Claude Code writes `rate_limits`
   locally on every turn (zero API calls):
   ```sh
   python3 "${CLAUDE_PLUGIN_ROOT}/scripts/leftover_schedule.py" install-statusline
   ```
   If the user already has a custom `statusLine` in `~/.claude/settings.json`,
   show them how to chain `leftover_record_usage.sh` instead of overwriting
   their existing status line.
3. Install the background scheduler (`launchd` on macOS, `cron` on Linux)
   polling every 15 minutes:
   ```sh
   python3 "${CLAUDE_PLUGIN_ROOT}/scripts/leftover_schedule.py" install --interval 15
   ```
4. Verify end-to-end without spending tokens:
   ```sh
   python3 "${CLAUDE_PLUGIN_ROOT}/scripts/leftover_usage.py" --pretty
   python3 "${CLAUDE_PLUGIN_ROOT}/scripts/leftover_dispatch.py" --dry-run --force
   ```

Report the config path, schedule status, and how to pause (`"enabled": false`),
inspect logs (`~/.local/share/sci-leftover/logs/`), or uninstall at any time.
