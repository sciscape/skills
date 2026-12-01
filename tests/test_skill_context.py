"""Tests for the Codex hook that explains the skills' Claude Code terms on use."""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

PLUGIN = Path(__file__).resolve().parents[1] / "plugins" / "sci"
HOOK = PLUGIN / "codex" / "skill_context.py"
SKILLS = sorted(p.parent.name for p in (PLUGIN / "skills").glob("*/SKILL.md"))
TIMEOUT = 30


def run_hook(
    stdin: str, plugin_root: str | None = None, env: dict[str, str] | None = None
) -> subprocess.CompletedProcess[str]:
    env = {**{k: v for k, v in os.environ.items() if k != "PLUGIN_ROOT"}, **(env or {})}
    if plugin_root:
        env["PLUGIN_ROOT"] = plugin_root
    return subprocess.run(
        [sys.executable, str(HOOK)],
        input=stdin,
        env=env,
        capture_output=True,
        text=True,
        timeout=TIMEOUT,
    )


def context(
    event: dict[str, object], plugin_root: str | None = None, env: dict[str, str] | None = None
) -> str | None:
    """The context the hook adds, or None when it stays silent."""
    proc = run_hook(json.dumps(event), plugin_root, env)
    assert proc.returncode == 0, proc.stderr
    if not proc.stdout.strip():
        return None
    out = json.loads(proc.stdout)
    assert list(out) == ["hookSpecificOutput"]
    assert out["hookSpecificOutput"]["hookEventName"] == event["hook_event_name"]
    return out["hookSpecificOutput"]["additionalContext"]


def prompt(text: str) -> dict[str, object]:
    return {"hook_event_name": "UserPromptSubmit", "prompt": text}


def bash(command: str, tool: str = "Bash", cwd: str | None = None) -> dict[str, object]:
    event: dict[str, object] = {
        "hook_event_name": "PreToolUse",
        "tool_name": tool,
        "tool_input": {"command": command},
    }
    if cwd:
        event["cwd"] = cwd
    return event


def skill_path(name: str, root: Path = PLUGIN) -> str:
    return f"{root}/skills/{name}/SKILL.md"


def test_skills_are_the_claude_code_ones() -> None:
    assert SKILLS == ["campaign", "research", "review", "setup", "status", "vote"]


@pytest.mark.parametrize("name", SKILLS)
def test_naming_a_skill_adds_the_terms(name: str) -> None:
    added = context(prompt(f'$sci:{name} "Does X hold?"'))
    assert added is not None
    assert f"`${{CLAUDE_PLUGIN_ROOT}}` is `{PLUGIN.resolve()}`" in added
    assert "{plugin_root}" not in added
    assert f'python3 "{PLUGIN.resolve()}/scripts/sciscape.py" subagent-message' in added


@pytest.mark.parametrize(
    "text",
    [
        "Run $sci:status please",
        "[$sci:vote](skill://sci/vote) up because",
        "$sci:research\n",
    ],
)
def test_names_anywhere_in_the_prompt(text: str) -> None:
    assert context(prompt(text)) is not None


@pytest.mark.parametrize(
    "text",
    [
        "How are my runs doing?",  # Codex may still pick the skill: then it opens the file
        "$sci:statuses",
        "$sci:status-check",
        "$sci:run-prompt",  # the agents' preload skills are not loaded in Codex
        "sci:research without a dollar sign",
        "$research",
    ],
)
def test_other_prompts_add_nothing(text: str) -> None:
    assert context(prompt(text)) is None


@pytest.mark.parametrize(
    "command",
    [
        f"cat {skill_path('research')}",
        f"sed -n '1,200p' '{skill_path('vote')}'",
        f'nl -ba "{skill_path("campaign")}" | head -100',
    ],
)
def test_opening_a_skill_adds_the_terms(command: str) -> None:
    assert context(bash(command)) is not None


@pytest.mark.parametrize(
    ("command", "cwd"),
    [
        ("cat SKILL.md", str(PLUGIN / "skills" / "research")),
        ("cat skills/research/SKILL.md", str(PLUGIN)),
        (f"cd {PLUGIN}/skills/research && cat SKILL.md", None),
        (f"cd '{PLUGIN}' ; cd skills && sed -n 1,80p ./status/SKILL.md", None),
        (f"cat {PLUGIN}//skills/./research/../vote/SKILL.md", None),
        (f"cat {PLUGIN}/skills/*/SKILL.md", None),
        (f"cat {PLUGIN}/skills/re[s]earch/SKILL.md", None),
        ("cat $SCI_TEST_PLUGIN/skills/research/SKILL.md", None),
        ('cat "${SCI_TEST_PLUGIN}/skills/research/SKILL.md"', None),
        ("cat ~/plugin/skills/research/SKILL.md", None),
        (f"cat '{PLUGIN}/skills/research/SKILL.md", None),  # unbalanced quote
    ],
)
def test_other_ways_to_name_a_skill_file(tmp_path: Path, command: str, cwd: str | None) -> None:
    (tmp_path / "plugin").symlink_to(PLUGIN, target_is_directory=True)
    env = {"SCI_TEST_PLUGIN": str(PLUGIN), "HOME": str(tmp_path)}
    assert context(bash(command, cwd=cwd), env=env) is not None


@pytest.mark.parametrize(
    ("command", "cwd"),
    [
        ("cat SKILL.md", str(PLUGIN / "skills")),
        ("cat SKILL.md", str(PLUGIN / "agents" / "skills" / "run-prompt")),
        (f"cd {PLUGIN}/agents/skills/run-prompt && cat SKILL.md", None),
        (f"cat {PLUGIN}/skills/*/README.md", None),
        ("cat /elsewhere/*/SKILL.md", None),
    ],
)
def test_other_skill_files_add_nothing(command: str, cwd: str | None) -> None:
    assert context(bash(command, cwd=cwd)) is None


def test_another_tools_plugin_root_is_not_passed_on(tmp_path: Path) -> None:
    added = context(prompt("$sci:status"), plugin_root=str(tmp_path))
    assert added is not None
    assert f"`${{CLAUDE_PLUGIN_ROOT}}` is `{PLUGIN.resolve()}`" in added
    assert str(tmp_path) not in added


def test_codex_plugin_root_is_used(tmp_path: Path) -> None:
    """Codex's PLUGIN_ROOT may name the cache folder through a link."""
    link = tmp_path / "cache" / "sci" / "0.1.0"
    link.parent.mkdir(parents=True)
    link.symlink_to(PLUGIN, target_is_directory=True)
    added = context(bash(f"cat {skill_path('status', link)}"), plugin_root=str(link))
    assert added is not None
    assert f"`${{CLAUDE_PLUGIN_ROOT}}` is `{link}`" in added
    # The resolved folder still counts when Codex names the link.
    assert context(bash(f"cat {skill_path('status')}"), plugin_root=str(link)) is not None


@pytest.mark.parametrize(
    "event",
    [
        bash(f"cat {PLUGIN}/agents/skills/run-prompt/SKILL.md"),
        bash(f"cat {PLUGIN}/skills/research/README.md"),
        bash("cat /elsewhere/skills/research/SKILL.md"),
        bash("cat skills/research/SKILL.md"),  # relative: not ours for sure
        bash(f"cat {skill_path('research')}", tool="apply_patch"),
        {"hook_event_name": "PreToolUse", "tool_name": "Bash", "tool_input": {}},
        {"hook_event_name": "SessionStart", "source": "startup"},
        {"hook_event_name": "UserPromptSubmit"},
        {"prompt": "$sci:status"},
    ],
)
def test_other_events_add_nothing(event: dict[str, object]) -> None:
    assert context(event) is None


@pytest.mark.parametrize("stdin", ["", "not json", "[]", '{"hook_event_name": 1}', "\xff"])
def test_bad_input_is_ignored(stdin: str) -> None:
    proc = run_hook(stdin)
    assert proc.returncode == 0
    assert proc.stdout == ""


def test_wiring() -> None:
    config = json.loads((PLUGIN / "codex" / "hooks.json").read_text(encoding="utf-8"))
    hooks = config["hooks"]
    assert sorted(hooks) == ["PreToolUse", "UserPromptSubmit"]
    [pre] = hooks["PreToolUse"]
    assert re.fullmatch(pre["matcher"], "Bash")
    assert "matcher" not in hooks["UserPromptSubmit"][0]
    for entry in (pre, hooks["UserPromptSubmit"][0]):
        [handler] = entry["hooks"]
        assert handler["command"] == 'python3 "${PLUGIN_ROOT}/codex/skill_context.py"'
