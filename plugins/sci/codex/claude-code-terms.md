# Reading the sci skills in Codex

The sci plugin's skills in `skills/` are written for Claude Code. Each Codex skill
in `codex/skills/` points at one of them. Follow that skill exactly as written,
reading its Claude Code terms as below. Where a term is not listed, it means the
same in Codex.

## Text in the skill

| Claude Code | In Codex |
| --- | --- |
| `${CLAUDE_PLUGIN_ROOT}` | The plugin folder: the folder that holds `codex/`, `skills/` and `scripts/`, two folders above this file. Write it as an absolute path. |
| A line that is only `` !`<command>` `` | Run the command now, before going on. Its output stands where the line is, exactly as if it were written there. If it fails, show the error and stop. |
| `!`pwd`` after "Project folder:" | The folder you were in when the skill started. |
| `$ARGUMENTS` | The text the user gave with the skill, or their request in plain words. |
| `/sci:<name>` | The `$sci:<name>` skill. |
| Front matter (`allowed-tools`, `argument-hint` and so on) | Not used. |
| "restart Claude Code" | Restart Codex. |

## Agents

Codex starts subagents without the plugin's agent definitions, so each gets one
message that loads the same agent note and context. Always spawn with a fresh
context (`fork_turns` `none`, or `fork_context` false), never with your history,
and pass the message unchanged.

- **"Start a `sci:researcher` agent whose entire prompt is `Start your sciscape
  run.`"**: spawn a subagent whose message is the output of

  ```sh
  python3 "<plugin folder>/scripts/sciscape.py" subagent-message researcher --root "<project folder>/sci-runs"
  ```

  Run it once per agent. When the prompt is the user's request instead, pass it
  through a quoted heredoc so the shell never interprets it:

  ```sh
  python3 "<plugin folder>/scripts/sciscape.py" subagent-message researcher --root "<project folder>/sci-runs" --request-file - <<'SCISCAPE_REQUEST'
  <the user's request, exactly as they wrote it>
  SCISCAPE_REQUEST
  ```

- **"Start one `sci:reviewer` agent whose prompt is the `task` line"**: spawn a
  subagent whose message is the output of

  ```sh
  python3 "<plugin folder>/scripts/sciscape.py" subagent-message reviewer --task-file "<task_file from the review output>"
  ```

- **Background and foreground**: Codex subagents run alongside you, and their
  approval requests reach the user either way, so a skill's "in the foreground"
  needs nothing extra.
- **SendMessage**: send the text to that subagent (`send_input`). Wait for agents
  with `wait_agent` only when you have nothing else to do.

## Permissions

`hooks/allow_research.py` approves nothing in Codex: Codex's own sandbox and
approval settings decide. Commands that reach the network, such as fetching
sciscape.io or running `sci`, may ask the user for approval. The plugin's other
hook still keeps the signing key out of reach.
