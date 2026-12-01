#!/usr/bin/env python3
"""Codex hook: explain the sci skills' Claude Code terms when one is used.

The sci skills are written for Claude Code. Codex loads them unchanged, so
this hook adds codex/terms.md to the model's context, with the plugin folder
filled in, at the moment a sci skill comes into play, and not otherwise:

- UserPromptSubmit, when the user names a skill ($sci:research and so on).
  Codex then puts the SKILL.md in context itself, with no tool call.
- PreToolUse on Bash, when the model opens one of the plugin's SKILL.md files.
  That is how Codex loads a skill it picked by its description. The file can be
  named in full, with ~ or a variable, by a pattern, or relative to the working
  folder or to a folder the command changes to first.

The hook keeps no memory, so the terms are added again each time a skill is
named or opened. That is on purpose: they must come back after Codex compacts
the conversation, and they are short.

It only adds context: it never blocks or approves anything, and it says nothing
when it cannot tell, or when anything goes wrong. Codex only: Claude Code does
not load codex/hooks.json.
"""

from __future__ import annotations

import contextlib
import glob
import json
import os
import re
import shlex
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
PLUGIN_ROOT = HERE.parent
TERMS = HERE / "terms.md"


def skill_names(root: Path) -> list[str]:
    return sorted(p.parent.name for p in (root / "skills").glob("*/SKILL.md"))


def same(path: str) -> str:
    """A path in the form that is equal for every name of the same file."""
    return os.path.normcase(os.path.realpath(path))


def plugin_root() -> str:
    """The plugin folder, named as Codex names it when that is this folder.

    PLUGIN_ROOT is a common name: another tool's value must not be passed on.
    Forward slashes work in every shell, Windows included.
    """
    named = os.environ.get("PLUGIN_ROOT")
    if named and same(named) == same(str(PLUGIN_ROOT)):
        return named.replace("\\", "/").rstrip("/") if os.name == "nt" else named.rstrip("/")
    return PLUGIN_ROOT.as_posix()


CD_RE = re.compile(
    r"""(?:^|[;&|(\n])\s*(?:cd|pushd|Set-Location|sl|chdir)\s+(?:--\s+)?("[^"]+"|'[^']+'|[^\s;&|)]+)""",
    re.I,
)
SKILL_WORD_RE = re.compile(r"""[^\s'"`;|&<>()=]*SKILL\.md""")


def words(command: str) -> list[str]:
    """Words of the command that may name a SKILL.md, without their quotes."""
    found = SKILL_WORD_RE.findall(command)
    with contextlib.suppress(ValueError):  # unbalanced quotes: the pattern still ran
        # Backslashes are path separators on Windows, not escapes.
        found += [w.strip("'\"") for w in shlex.split(command, posix=os.name != "nt")]
    return [w for w in dict.fromkeys(found) if w.endswith("SKILL.md")]


def expand(word: str) -> str:
    return os.path.expanduser(os.path.expandvars(word))


def folders(command: str, cwd: str) -> list[str]:
    """The working folder, and each folder the command changes to."""
    found = [cwd]
    for target in CD_RE.findall(command):
        found.append(os.path.join(found[-1], expand(target.strip("'\""))))
    return found


def names_a_skill(prompt: str, names: list[str]) -> bool:
    pattern = rf"\$sci:(?:{'|'.join(map(re.escape, names))})(?![\w-])"
    return bool(names) and re.search(pattern, prompt) is not None


def opens_a_skill(command: str, names: list[str], cwd: str) -> bool:
    skills = {same(str(PLUGIN_ROOT / "skills" / name / "SKILL.md")) for name in names}
    for word in words(command):
        for folder in folders(command, cwd):
            path = os.path.join(folder, expand(word))
            paths = glob.glob(path) if any(ch in word for ch in "*?[") else [path]
            if any(same(p) in skills for p in paths):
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
        cwd = event.get("cwd")
        return isinstance(command, str) and opens_a_skill(
            command, names, cwd if isinstance(cwd, str) and cwd else os.getcwd()
        )
    return False


def terms() -> str:
    return TERMS.read_text(encoding="utf-8").replace("{plugin_root}", plugin_root())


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
