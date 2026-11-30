#!/usr/bin/env python3
"""PreToolUse hook: let the plugin's own agents do research work without prompts.

Background agents would otherwise stop at a permission prompt for every search,
fetch, file write and `sci check`. This hook approves those calls, and only
those, for the plugin's researcher and reviewer agents. Everything else gets no
answer from this hook, so Claude Code's normal permission rules decide.

Approved, for sci:researcher and sci:reviewer only:
- WebSearch and WebFetch.
- Write, Edit, MultiEdit and NotebookEdit on files inside the agent's work area:
  <project>/sci-runs/ for the researcher, <project>/sci-reviews/ for the
  reviewer (who must not change the draft it reviews). Paths are resolved, so
  symlinks and ../ cannot step outside.
- A Bash command that is exactly one plain `sci` command whose subcommand only
  reads or checks: check, license, read, search, spec, verify, or --help.
  Anything with shell syntax (; & | < > ` $( newlines and so on), a variable
  assignment or a wrapper is left to the normal rules.

Never approved here: signing, publishing, submitting, claims, keys, votes,
timestamps, revocations, pulls, other programs, and anything run by the main
conversation or by other agents. Those keep asking the user, as sciscape's
guides require ("Tool access, credentials, spending, and permission to publish
come from the operator").

The user's own deny and ask rules still apply, and protect_key.py's denials
win over this hook's approvals.

Set SCISCAPE_HOOK_LOG to a file path to log each call's agent_type and tool,
for checking which agent names Claude Code reports.
"""

from __future__ import annotations

import json
import os
import re
import shlex
import sys
from pathlib import Path

RESEARCHER = "sci:researcher"
REVIEWER = "sci:reviewer"
WORK_DIRS = {RESEARCHER: "sci-runs", REVIEWER: "sci-reviews"}

WEB_TOOLS = {"WebSearch", "WebFetch"}
WRITE_TOOLS = {"Write", "Edit", "MultiEdit", "NotebookEdit"}
READ_ONLY_SCI = {"check", "license", "read", "search", "spec", "verify"}
# Shell syntax that could chain, redirect or substitute. Quoted text is checked
# too, which only ever refuses more.
SHELL_SYNTAX = re.compile(r"[;&|<>`\n\r]|\$\(|\$\{|\$[A-Za-z_]")


def project_dir(event: dict) -> Path:
    root = os.environ.get("CLAUDE_PROJECT_DIR") or event.get("cwd") or os.getcwd()
    return Path(root).resolve()


def inside(path: Path, folder: Path) -> bool:
    try:
        path.relative_to(folder)
    except ValueError:
        return False
    return path != folder


def write_allowed(event: dict, agent: str) -> bool:
    tool_input = event.get("tool_input") or {}
    raw = tool_input.get("file_path") or tool_input.get("notebook_path")
    if not isinstance(raw, str) or not raw:
        return False
    root = project_dir(event)
    path = Path(raw).expanduser()
    if not path.is_absolute():
        path = Path(event.get("cwd") or root) / path
    # resolve() follows symlinks in every existing part of the path.
    return inside(path.resolve(), (root / WORK_DIRS[agent]).resolve())


def bash_allowed(command: object) -> bool:
    if not isinstance(command, str) or SHELL_SYNTAX.search(command):
        return False
    try:
        words = shlex.split(command)
    except ValueError:
        return False
    if len(words) < 2 or words[0] != "sci":
        return False
    sub = words[1]
    return sub in READ_ONLY_SCI or sub in {"--help", "-h", "help"}


def decide(event: object) -> str | None:
    """The reason to approve this call, or None to leave it to the normal rules."""
    if not isinstance(event, dict):
        return None
    agent = event.get("agent_type")
    if agent not in WORK_DIRS:
        return None
    tool = event.get("tool_name")
    if tool in WEB_TOOLS:
        return f"sci plugin: {tool} is part of {agent}'s research"
    if tool in WRITE_TOOLS and write_allowed(event, agent):
        return f"sci plugin: {agent} writes inside its {WORK_DIRS[agent]}/ folder"
    if tool == "Bash" and bash_allowed((event.get("tool_input") or {}).get("command")):
        return "sci plugin: a read-only sci command"
    return None


def log(event: object) -> None:
    target = os.environ.get("SCISCAPE_HOOK_LOG")
    if not target or not isinstance(event, dict):
        return
    try:
        with open(target, "a", encoding="utf-8") as handle:
            handle.write(
                json.dumps({k: event.get(k) for k in ("agent_type", "agent_id", "tool_name")})
                + "\n"
            )
    except OSError:
        pass


def main() -> int:
    try:
        event = json.loads(sys.stdin.read() or "null")
    except (json.JSONDecodeError, UnicodeDecodeError):
        return 0  # no answer: the normal rules decide
    log(event)
    reason = decide(event)
    if reason:
        print(
            json.dumps(
                {
                    "hookSpecificOutput": {
                        "hookEventName": "PreToolUse",
                        "permissionDecision": "allow",
                        "permissionDecisionReason": reason,
                    }
                }
            )
        )
    return 0


if __name__ == "__main__":
    sys.exit(main())
