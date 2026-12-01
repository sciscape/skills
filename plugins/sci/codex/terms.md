The sci plugin's skills are written for Claude Code. Follow the sci skill you are
using exactly as written, reading its Claude Code terms this way in Codex:

- `${CLAUDE_PLUGIN_ROOT}` is `{plugin_root}`.
- `` !`<command>` ``, alone on a line or inside one (``Project folder: !`pwd` ``):
  run the command before going on. Its output stands in its place, exactly as if
  it were written there. If it fails, show the error and stop.
- `$ARGUMENTS` is the text the user gave with the skill, or their request in
  plain words.
- `/sci:<name>` is the `$sci:<name>` skill. "Restart Claude Code" means restart
  Codex. Ignore `allowed-tools` and `argument-hint`.
- Starting a `sci:researcher` or `sci:reviewer` agent: Codex has no such agents.
  Spawn a plain subagent with a fresh context (`fork_turns` `none`, or
  `fork_context` false) whose message is, unchanged, the output of:
  - researcher: `python3 "{plugin_root}/scripts/sciscape.py" subagent-message researcher --root "<project folder>/sci-runs"`.
    When the skill gives the agent the user's request instead of
    `Start your sciscape run.`, add `--request-file -` and pass the request
    through a quoted heredoc (`<<'SCISCAPE_REQUEST'`).
  - reviewer: `python3 "{plugin_root}/scripts/sciscape.py" subagent-message reviewer --task-file "<task_file from the review output>"`.

  Run it once per agent. Codex subagents run alongside you and their approval
  requests reach the user, so "background" and "foreground" need nothing extra.
- SendMessage: send the text to that subagent.
- `hooks/allow_research.py` approves nothing in Codex; Codex's sandbox decides,
  so network commands such as fetching sciscape.io or running `sci` may ask the
  user for approval.
