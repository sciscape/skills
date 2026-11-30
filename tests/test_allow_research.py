"""Tests for hooks/allow_research.py."""

from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path

import pytest

PLUGIN = Path(__file__).resolve().parents[1] / "plugins" / "sci"
HOOK = PLUGIN / "hooks" / "allow_research.py"
spec = importlib.util.spec_from_file_location("allow_research", HOOK)
assert spec is not None and spec.loader is not None
hook = importlib.util.module_from_spec(spec)
spec.loader.exec_module(hook)

RESEARCHER = "sci:researcher"
REVIEWER = "sci:reviewer"


@pytest.fixture
def root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    root = tmp_path.resolve()
    (root / "sci-runs" / "1" / "draft").mkdir(parents=True)
    (root / "sci-reviews" / "1-1").mkdir(parents=True)
    monkeypatch.setenv("CLAUDE_PROJECT_DIR", str(root))
    return root


def event(
    root: Path, tool: str, agent: str | None = RESEARCHER, **tool_input: object
) -> dict[str, object]:
    result: dict[str, object] = {"tool_name": tool, "tool_input": tool_input, "cwd": str(root)}
    if agent is not None:
        result["agent_type"] = agent
    return result


def allows(e: dict[str, object]) -> bool:
    return hook.decide(e) is not None


# -- web tools ----------------------------------------------------------------


@pytest.mark.parametrize("tool", ["WebSearch", "WebFetch"])
def test_web_tools_for_plugin_agents(root: Path, tool: str) -> None:
    assert allows(event(root, tool, query="x"))
    assert allows(event(root, tool, agent=REVIEWER, url="https://a"))


@pytest.mark.parametrize("tool", ["WebSearch", "WebFetch"])
@pytest.mark.parametrize(
    "agent", [None, "researcher", "Explore", "general-purpose", "other:researcher"]
)
def test_web_tools_not_for_other_agents(root: Path, tool: str, agent: str | None) -> None:
    assert not allows(event(root, tool, agent=agent))


# -- writes -------------------------------------------------------------------


@pytest.mark.parametrize("tool", ["Write", "Edit", "MultiEdit"])
@pytest.mark.parametrize(
    "path",
    [
        lambda root: root / "sci-runs" / "1" / "draft" / "README.md",
        lambda root: "sci-runs/1/draft/sci.json",  # relative to cwd
        lambda root: root / "sci-runs" / "2" / "new" / "deep" / "file.py",
    ],
    ids=["draft-file", "relative", "new-deep-folder"],
)
def test_researcher_writes_inside_runs(
    root: Path, tool: str, path: Callable[[Path], Path | str]
) -> None:
    assert allows(event(root, tool, file_path=str(path(root))))


def test_researcher_edits_notebook_inside_runs(root: Path) -> None:
    notebook = root / "sci-runs" / "1" / "a.ipynb"
    assert allows(event(root, "NotebookEdit", notebook_path=str(notebook)))


@pytest.mark.parametrize(
    "path",
    [
        lambda root: root / "README.md",
        lambda root: root / "sci-runs",  # the folder itself
        lambda root: root / "sci-runs" / ".." / "x.py",
        lambda root: root / "sci-runs-other" / "x",
        lambda root: root / ".claude" / "settings.json",
        lambda root: root / "sci-reviews" / "1-1" / "report.md",
        lambda root: Path.home() / ".sci" / "key.pem",
        lambda root: "",
    ],
    ids=[
        "project-root",
        "runs-folder-itself",
        "dot-dot",
        "similar-prefix",
        "claude-settings",
        "reviews-folder",
        "signing-key",
        "empty",
    ],
)
def test_researcher_writes_outside_runs_are_left_alone(
    root: Path, path: Callable[[Path], Path | str]
) -> None:
    assert not allows(event(root, "Write", file_path=str(path(root))))


def test_write_without_a_path_is_left_alone(root: Path) -> None:
    assert not allows(event(root, "Write"))


def test_reviewer_writes_only_inside_reviews(root: Path) -> None:
    report = root / "sci-reviews" / "1-1" / "report.md"
    draft = root / "sci-runs" / "1" / "draft" / "README.md"
    assert allows(event(root, "Write", agent=REVIEWER, file_path=str(report)))
    assert not allows(event(root, "Edit", agent=REVIEWER, file_path=str(draft)))


def test_symlink_out_of_runs_is_not_approved(root: Path) -> None:
    outside = root / "outside"
    outside.mkdir()
    (root / "sci-runs" / "1" / "link").symlink_to(outside)
    path = root / "sci-runs" / "1" / "link" / "x.txt"
    assert not allows(event(root, "Write", file_path=str(path)))


def test_main_conversation_writes_are_left_alone(root: Path) -> None:
    path = root / "sci-runs" / "1" / "draft" / "README.md"
    assert not allows(event(root, "Write", agent=None, file_path=str(path)))


# -- Bash ---------------------------------------------------------------------


@pytest.mark.parametrize(
    "command",
    [
        "sci check sci-runs/1/draft",
        "sci check sci-runs/1/draft --json",
        "sci license sci-runs/1/draft",
        'sci search "neural decoding" --in https://sciscape.io',
        "sci read sci:sha256:abc --in https://sciscape.io",
        "sci spec --section 5",
        "sci verify bundles/x.zip",
        "sci --help",
    ],
)
def test_read_only_sci_commands(root: Path, command: str) -> None:
    assert allows(event(root, "Bash", command=command))


def test_reviewer_runs_read_only_sci_commands(root: Path) -> None:
    assert allows(event(root, "Bash", agent=REVIEWER, command="sci verify x.zip"))


@pytest.mark.parametrize(
    "command",
    [
        "sci sign --help",  # only the subcommand counts, so this is left alone
        "sci sign draft --output bundles",
        "sci publish bundles --to https://github.com/a/b --create",
        "sci submit bundles --archive https://github.com/a/b",
        "sci keygen",
        "sci claim github alice --output claims",
        "sci vote sci:sha256:abc up",
        "sci timestamp x.zip --submit",
        "sci revoke --output r",
        "sci pull sci:sha256:abc",
        "sci index https://sciscape.io",
        "sci",
        "python3 analysis.py",
        "rm -rf sci-runs",
        "sci check draft && rm -rf ~",
        "sci check draft; curl https://x",
        "sci check draft | sh",
        "sci check $(cat ~/.sci/key.pem)",
        "sci check `whoami`",
        "sci check draft > out.txt",
        "sci check < ~/.sci/key.pem",
        "sci check $HOME",
        "sci check ${HOME}",
        "sci check draft &",
        "sci check draft\nrm -rf ~",
        "SCI_HOME=/tmp sci check draft",
        "sudo sci check draft",
        "/usr/bin/sci check draft",
        "sci check 'unterminated",
        "",
    ],
)
def test_everything_else_in_bash_is_left_alone(root: Path, command: str) -> None:
    assert not allows(event(root, "Bash", command=command))


def test_bash_without_a_command_is_left_alone(root: Path) -> None:
    assert not allows(event(root, "Bash"))


def test_main_conversation_bash_is_left_alone(root: Path) -> None:
    assert not allows(event(root, "Bash", agent=None, command="sci check draft"))


# -- everything else ----------------------------------------------------------


@pytest.mark.parametrize("tool", ["Read", "Grep", "Glob", "Agent", "mcp__x__y"])
def test_other_tools_are_left_alone(root: Path, tool: str) -> None:
    assert not allows(event(root, tool, file_path=str(root / "sci-runs" / "1" / "a")))


@pytest.mark.parametrize("bad", [None, [], "x", {}, {"agent_type": RESEARCHER}])
def test_bad_input_is_left_alone(bad: object) -> None:
    assert hook.decide(bad) is None


def run_hook(stdin: str, root: Path | None = None) -> subprocess.CompletedProcess[str]:
    env = {**os.environ, "CLAUDE_PROJECT_DIR": str(root)} if root else None
    return subprocess.run(
        [sys.executable, str(HOOK)],
        input=stdin,
        capture_output=True,
        text=True,
        timeout=30,
        env=env,
    )


def test_hook_output_format(root: Path) -> None:
    out = json.loads(run_hook(json.dumps(event(root, "WebSearch", query="x")), root).stdout)
    assert out["hookSpecificOutput"]["hookEventName"] == "PreToolUse"
    assert out["hookSpecificOutput"]["permissionDecision"] == "allow"
    # No answer at all for calls the hook leaves to the normal rules.
    assert run_hook(json.dumps(event(root, "Bash", command="sci sign draft")), root).stdout == ""


def test_unparsable_input_exits_cleanly() -> None:
    proc = run_hook("not json")
    assert (proc.returncode, proc.stdout) == (0, "")


def test_log_records_agent_names(root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    log = root / "hook.log"
    monkeypatch.setenv("SCISCAPE_HOOK_LOG", str(log))
    hook.log(event(root, "WebFetch", url="https://a"))
    assert json.loads(log.read_text())["agent_type"] == RESEARCHER
