#!/usr/bin/env python3
"""Codex hook: explain the sci skills' Claude Code terms when one is used.

The sci skills are written for Claude Code. Codex loads them unchanged, so
this hook adds codex/terms.md to the model's context, with the plugin folder
filled in, at the moment a sci skill comes into play, and not otherwise:

- UserPromptSubmit, when the user names a skill ($sci:research and so on).
  Codex then puts the SKILL.md in context itself, with no tool call.
- PreToolUse on Bash, when the model opens one of the plugin's SKILL.md files.
  That is how Codex loads a skill it picked by its description.

It only adds context: it never blocks or approves anything, and it says nothing
when it cannot tell, or when anything goes wrong. Codex only: Claude Code does
not load codex/hooks.json.
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
PLUGIN_ROOT = HERE.parent
TERMS = HERE / "terms.md"


def skill_names(root: Path) -> list[str]:
    return sorted(p.parent.name for p in (root / "skills").glob("*/SKILL.md"))


def roots() -> list[str]:
    """The plugin folder as Codex names it and as resolved, without duplicates."""
    found = []
    for value in (os.environ.get("PLUGIN_ROOT"), str(PLUGIN_ROOT)):
        if value:
            for form in (value.rstrip("/"), os.path.realpath(value)):
                if form not in found:
                    found.append(form)
    return found


def names_a_skill(prompt: str, names: list[str]) -> bool:
    pattern = rf"\$sci:(?:{'|'.join(map(re.escape, names))})(?![\w-])"
    return bool(names) and re.search(pattern, prompt) is not None


def opens_a_skill(command: str, names: list[str]) -> bool:
    for root in roots():
        for name in names:
            if f"{root}/skills/{name}/SKILL.md" in command:
                return True
    return False


def wants_terms(event: dict[str, object]) -> bool:
    names = skill_names(PLUGIN_ROOT)
    kind = event.get("hook_event_name")
    if kind == "UserPromptSubmit":
        prompt = event.get("prompt")
        return isinstance(prompt, str) and names_a_skill(prompt, names)
    if kind == "PreToolUse" and event.get("tool_name") == "Bash":
        tool_input = event.get("tool_input")
        command = tool_input.get("command") if isinstance(tool_input, dict) else None
        return isinstance(command, str) and opens_a_skill(command, names)
    return False


def terms() -> str:
    return TERMS.read_text(encoding="utf-8").replace("{plugin_root}", roots()[0])


def main() -> int:
    with contextlib.suppress(Exception):
        event = json.loads(sys.stdin.buffer.read().decode("utf-8", "replace"))
        if isinstance(event, dict) and wants_terms(event):
            output = {
                "hookSpecificOutput": {
                    "hookEventName": event["hook_event_name"],
                    "additionalContext": terms(),
                }
            }
            json.dump(output, sys.stdout)
    return 0


if __name__ == "__main__":
    sys.exit(main())
