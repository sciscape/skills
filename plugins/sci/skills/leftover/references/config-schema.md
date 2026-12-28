# `/sci:leftover` Config Schema Reference

Default config path: `~/.config/sci-leftover/config.json` (override with `SCI_LEFTOVER_CONFIG`).

## Top-level fields

| Field | Type | Default | Description |
| --- | --- | --- | --- |
| `version` | int | `1` | Schema version. |
| `enabled` | bool | `true` | Master kill switch. Set `false` to pause all scheduled runs without uninstalling. |
| `sciscape` | object | — | Sciscape origin and publishing settings. |
| `usage` | object | — | Quota source and 5h/7d trigger thresholds. |
| `runner` | object | — | Headless Claude Code CLI invocation, idle guard, cooldown, and directories. |
| `selection` | object | — | How targets are chosen from `targets`. |
| `targets` | array | `[]` | Ordered list of projects/campaigns/questions to work on. |

## `sciscape`

- `origin` (string, default `"https://sciscape.io"`): Sciscape base URL.
- `publish.mode` (`"auto"` | `"draft_only"`, default `"auto"`):
  - `"auto"`: Run `sci license`, `sci check`, `sci sign`, `sci verify`, `sci publish`, and `sci submit` automatically when a finding is solid and credentials are configured.
  - `"draft_only"`: Prepare and check the draft (`sci license`, `sci check`), save it under the run directory, and stop before signing/publishing.
- `publish.account` (string): Account argument for `sci submit --account ...`, e.g. `"github alice"`, `"huggingface Alice"`, or `"domain example.org"`.
- `publish.archive` (string): Public archive URL for `sci publish --to ...`, e.g. `"https://github.com/alice/sci-archive"`.
- `publish.fallback_to_draft` (bool, default `true`): When `mode` is `"auto"` but `sci`, signing key, account, or archive is missing, prepare a checked draft instead of failing.

Individual targets may override `publish_mode` (`"auto"` or `"draft_only"`).

## `usage`

- `source` (`"auto"` | `"status_cache"` | `"oauth"` | `"command"`, default `"auto"`):
  - `"auto"` tries: `custom_command` (if set) -> fresh `status_cache_path` -> Claude OAuth usage API (`~/.claude/.credentials.json` or macOS Keychain).
- `status_cache_path` (string, default `"~/.cache/sci-leftover/usage.json"`): File written by `leftover_record_usage.sh`.
- `max_cache_age_minutes` (number, default `180`): Max age of the statusLine cache before falling back to OAuth.
- `custom_command` (string | null): Optional shell command that prints JSON:
  ```json
  {
    "five_hour": {"used_percentage": 42.0, "resets_at": "2026-12-25T05:00:00Z"},
    "seven_day": {"used_percentage": 61.5, "resets_at": "2026-12-28T00:00:00Z"}
  }
  ```
- `windows.five_hour` / `windows.seven_day`:
  - `enabled` (bool)
  - `trigger_within_minutes` (number): Only trigger when `0 < minutes_until_reset <= trigger_within_minutes`.
  - `max_used_percent` (number): Only trigger when `used_percentage <= max_used_percent`.
  - `stop_at_percent` (number): Soft headroom ceiling communicated to the run (`budget_remaining_percent = stop_at_percent - used_percentage`).

## `runner`

- `command` (string, default `"claude"`): CLI binary to invoke.
- `model` (string | null): Optional `--model` flag passed to `claude`.
- `permission_mode` (string | null, default `"bypassPermissions"`): Passed via `--permission-mode` for unattended headless runs.
- `max_turns` (int | null, default `40`): Passed via `--max-turns` to bound a single leftover run.
- `min_idle_minutes` (number, default `15`): Skip triggering if Claude Code session files under `~/.claude/projects` were modified more recently than this.
- `cooldown_minutes` (number, default `45`): Minimum minutes between dispatched runs.
- `work_dir` (string, default `"~/.local/share/sci-leftover/runs"`): Per-run workspace root.
- `log_dir` (string, default `"~/.local/share/sci-leftover/logs"`): Per-run stdout/stderr log directory.
- `use_sci_plugin` (bool, default `false`): If `true` and the target is a `campaign`, pass `/sci:research --campaign <id>` instead of the self-contained researcher prompt.

## `targets`

Each target has:
- `id` (string, unique)
- `type` (`"campaign"` | `"field"` | `"question"` | `"custom"`)
- `enabled` (bool, default `true`)
- `notes` (string, optional): Extra guidance appended to the prompt.
- `publish_mode` (`"auto"` | `"draft_only"`, optional): Overrides `sciscape.publish.mode`.

Type-specific fields:
- `campaign`: `campaign_id` (64-char hex digest or `sci:sha256:...` or Sciscape URL), optional `title`.
- `field`: `field` (Sciscape field slug, e.g. `"neuroscience"`, `"machine-learning"`).
- `question`: `question` (research question text).
- `custom`: `prompt` (instruction text), optional `cwd` (working directory).
