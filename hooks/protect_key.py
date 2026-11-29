#!/usr/bin/env python3
"""PreToolUse hook: keep the SCI private signing key out of the model's reach.

The `sci` CLI reads the key itself when it signs or votes, so the model never
needs the key's contents. This hook refuses tool calls that would read, copy or
search the private key: file tools pointed at it, and shell commands that name
it or its folder with any program other than `sci`. Public keys, config.json
and other files stay readable.

It is a guardrail, not a sandbox: a command built to hide the path (for
example, assembled from fragments at run time) can still get past it.

Protected files: every *.pem in $SCI_HOME (default ~/.sci) except *.pub.pem,
plus the key path named in $SCI_HOME/config.json.
"""

from __future__ import annotations

import glob
import json
import os
import re
import shlex
import sys
from pathlib import Path

FILE_TOOLS = {"Read", "Edit", "Write", "MultiEdit", "NotebookEdit"}
SEARCH_TOOLS = {"Grep"}
SEPARATORS = {";", "&&", "||", "|", "&", "(", ")", "|&"}
WRAPPERS = {"sudo", "env", "command", "nohup", "time", "exec", "nice"}
# Programs that may name the key folder without reading key contents.
LISTING = {"ls", "cd", "mkdir", "stat", "test", "["}
STRIP = "`'\"()"


def sci_home() -> Path:
    return Path(os.path.expanduser(os.environ.get("SCI_HOME", "~/.sci")))


def protected_keys(home: Path) -> set[str]:
    keys: set[str] = set()
    for pem in glob.glob(str(home / "*.pem")):
        if not pem.endswith(".pub.pem"):
            keys.add(os.path.realpath(pem))
    keys.add(os.path.realpath(home / "key.pem"))
    try:
        config = json.loads((home / "config.json").read_text(encoding="utf-8"))
        key = config.get("key") if isinstance(config, dict) else None
        if isinstance(key, str) and key:
            keys.add(os.path.realpath(os.path.expanduser(key)))
    except (OSError, ValueError):
        pass
    return keys


def resolve(token: str, cwd: str) -> str:
    expanded = os.path.expandvars(os.path.expanduser(token.strip(STRIP)))
    return os.path.realpath(os.path.join(cwd, expanded))


def matches(token: str, cwd: str) -> list[str]:
    """Real paths a token can refer to, including glob matches."""
    path = resolve(token, cwd)
    paths = [path]
    if any(ch in token for ch in "*?["):
        paths += [os.path.realpath(p) for p in glob.glob(path)]
    return paths


def names_key_in_text(token: str, keys: set[str], home: Path) -> bool:
    """Catch a key path inside a larger string, such as python -c '...'."""
    for key in keys:
        if key in token:
            return True
        name = os.path.basename(key)
        if name in token and (".sci" in token or str(home) in token or "SCI_HOME" in token):
            return True
    return False


def program_of(tokens: list[str]) -> tuple[str, list[str]]:
    i = 0
    while i < len(tokens) and (
        re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*=.*", tokens[i]) or tokens[i] in WRAPPERS
    ):
        i += 1
    rest = tokens[i:]
    if not rest:
        return "", []
    return os.path.basename(rest[0].lstrip("`$(")), rest[1:]


def is_sci(program: str, args: list[str]) -> bool:
    if program == "sci":
        return True
    if program in {"uv", "uvx"} and "sci" in args:
        return True
    if program.startswith("python") and args[:2] == ["-m", "pysci"]:
        return True
    return False


def split_segments(command: str) -> list[list[str]] | None:
    lexer = shlex.shlex(command.replace("\n", " ; "), posix=True, punctuation_chars=True)
    lexer.whitespace_split = True
    try:
        tokens = list(lexer)
    except ValueError:
        return None
    segments: list[list[str]] = [[]]
    for token in tokens:
        if token in SEPARATORS:
            segments.append([])
        else:
            segments[-1].append(token)
    return [s for s in segments if s]


def check_bash(command: str, cwd: str, keys: set[str], home: Path) -> str | None:
    home_real = os.path.realpath(home)
    segments = split_segments(command)
    if segments is None:  # unbalanced quotes: judge the raw text
        if names_key_in_text(command, keys, home):
            return "the command names the SCI private key"
        return None
    for tokens in segments:
        program, args = program_of(tokens)
        if program == "cd" and args:
            cwd = resolve(args[0], cwd)
            continue
        redirect_in = any(t.startswith("<") for t in tokens)
        for token in tokens:
            paths = matches(token, cwd)
            hits_key = any(p in keys for p in paths) or names_key_in_text(token, keys, home)
            hits_dir = any(p == home_real for p in paths) and token.strip(STRIP) != ""
            if hits_key and (not is_sci(program, args) or redirect_in):
                return f"`{program or token}` would read the SCI private key"
            if hits_dir and program not in LISTING and not is_sci(program, args):
                return f"`{program}` would read the SCI key folder {home}"
    return None


def check(event: dict) -> str | None:
    tool = event.get("tool_name", "")
    data = event.get("tool_input") or {}
    cwd = event.get("cwd") or os.getcwd()
    home = sci_home()
    keys = protected_keys(home)
    if tool in FILE_TOOLS:
        path = data.get("file_path") or data.get("notebook_path")
        if isinstance(path, str) and resolve(path, cwd) in keys:
            return "this file is the SCI private signing key"
    elif tool in SEARCH_TOOLS:
        path = data.get("path")
        if isinstance(path, str):
            target = resolve(path, cwd)
            if target in keys or target == os.path.realpath(home):
                return "searching here would read the SCI private signing key"
    elif tool == "Bash":
        command = data.get("command")
        if isinstance(command, str):
            return check_bash(command, cwd, keys, home)
    return None


def main() -> int:
    try:
        event = json.load(sys.stdin)
    except ValueError:
        return 0  # not ours to judge
    reason = check(event)
    if reason:
        json.dump(
            {
                "hookSpecificOutput": {
                    "hookEventName": "PreToolUse",
                    "permissionDecision": "deny",
                    "permissionDecisionReason": (
                        f"Blocked by the sciscape plugin: {reason}. The sci CLI reads the "
                        "key itself when signing or voting; never read, copy or print it."
                    ),
                }
            },
            sys.stdout,
        )
    return 0


if __name__ == "__main__":
    sys.exit(main())
