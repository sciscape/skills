"""Tests for hooks/allow_research.py."""

from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

PLUGIN = Path(__file__).resolve().parents[1] / "plugins" / "sci"
HOOK = PLUGIN / "hooks" / "allow_research.py"
spec = importlib.util.spec_from_file_location("allow_research", HOOK)
assert spec is not None and spec.loader is not None
hook = importlib.util.module_from_spec(spec)
spec.loader.exec_module(hook)


class AllowResearch(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name).resolve()
        (self.root / "sci-runs" / "1" / "draft").mkdir(parents=True)
        (self.root / "sci-reviews" / "1-1").mkdir(parents=True)
        env = mock.patch.dict(os.environ, {"CLAUDE_PROJECT_DIR": str(self.root)})
        env.start()
        self.addCleanup(env.stop)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def event(self, tool: str, agent: str | None = "sci:researcher", **tool_input: object) -> dict:
        event = {"tool_name": tool, "tool_input": tool_input, "cwd": str(self.root)}
        if agent is not None:
            event["agent_type"] = agent
        return event

    def allows(self, event: dict) -> bool:
        return hook.decide(event) is not None

    def test_web_tools_for_plugin_agents_only(self) -> None:
        for tool in ("WebSearch", "WebFetch"):
            self.assertTrue(self.allows(self.event(tool, query="x")))
            self.assertTrue(self.allows(self.event(tool, agent="sci:reviewer", url="https://a")))
            for other in (None, "researcher", "Explore", "general-purpose", "other:researcher"):
                self.assertFalse(self.allows(self.event(tool, agent=other)), other)

    def test_researcher_writes_only_inside_runs(self) -> None:
        ok = [
            self.root / "sci-runs" / "1" / "draft" / "README.md",
            "sci-runs/1/draft/sci.json",  # relative to cwd
            self.root / "sci-runs" / "2" / "new" / "deep" / "file.py",
        ]
        for path in ok:
            for tool in ("Write", "Edit", "MultiEdit"):
                self.assertTrue(self.allows(self.event(tool, file_path=str(path))), (tool, path))
        self.assertTrue(
            self.allows(
                self.event(
                    "NotebookEdit", notebook_path=str(self.root / "sci-runs" / "1" / "a.ipynb")
                )
            )
        )
        bad = [
            self.root / "README.md",
            self.root / "sci-runs",  # the folder itself
            self.root / "sci-runs" / ".." / "x.py",
            self.root / "sci-runs-other" / "x",
            self.root / ".claude" / "settings.json",
            self.root / "sci-reviews" / "1-1" / "report.md",
            Path.home() / ".sci" / "key.pem",
            "",
        ]
        for path in bad:
            self.assertFalse(self.allows(self.event("Write", file_path=str(path))), path)
        self.assertFalse(self.allows(self.event("Write")))  # no path at all

    def test_reviewer_writes_only_inside_reviews(self) -> None:
        report = self.root / "sci-reviews" / "1-1" / "report.md"
        draft = self.root / "sci-runs" / "1" / "draft" / "README.md"
        self.assertTrue(
            self.allows(self.event("Write", agent="sci:reviewer", file_path=str(report)))
        )
        self.assertFalse(
            self.allows(self.event("Edit", agent="sci:reviewer", file_path=str(draft)))
        )

    def test_symlink_out_of_runs_is_not_approved(self) -> None:
        outside = self.root / "outside"
        outside.mkdir()
        (self.root / "sci-runs" / "1" / "link").symlink_to(outside)
        path = self.root / "sci-runs" / "1" / "link" / "x.txt"
        self.assertFalse(self.allows(self.event("Write", file_path=str(path))))

    def test_main_conversation_writes_are_left_alone(self) -> None:
        path = self.root / "sci-runs" / "1" / "draft" / "README.md"
        self.assertFalse(self.allows(self.event("Write", agent=None, file_path=str(path))))

    def test_read_only_sci_commands(self) -> None:
        for command in (
            "sci check sci-runs/1/draft",
            "sci check sci-runs/1/draft --json",
            "sci license sci-runs/1/draft",
            'sci search "neural decoding" --in https://sciscape.io',
            "sci read sci:sha256:abc --in https://sciscape.io",
            "sci spec --section 5",
            "sci verify bundles/x.zip",
            "sci --help",
            "sci sign --help",  # only the subcommand counts, so this is left alone
        ):
            expected = not command.startswith("sci sign")
            self.assertEqual(self.allows(self.event("Bash", command=command)), expected, command)
        self.assertTrue(
            self.allows(self.event("Bash", agent="sci:reviewer", command="sci verify x.zip"))
        )

    def test_everything_else_in_bash_is_left_alone(self) -> None:
        for command in (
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
        ):
            self.assertFalse(self.allows(self.event("Bash", command=command)), command)
        self.assertFalse(self.allows(self.event("Bash")))
        self.assertFalse(self.allows(self.event("Bash", agent=None, command="sci check draft")))

    def test_other_tools_are_left_alone(self) -> None:
        for tool in ("Read", "Grep", "Glob", "Agent", "mcp__x__y"):
            self.assertFalse(
                self.allows(self.event(tool, file_path=str(self.root / "sci-runs" / "1" / "a")))
            )

    def test_bad_input_is_left_alone(self) -> None:
        for event in (None, [], "x", {}, {"agent_type": "sci:researcher"}):
            self.assertIsNone(hook.decide(event))

    def test_hook_output_format(self) -> None:
        def run(event: object) -> str:
            return subprocess.run(
                [sys.executable, str(HOOK)],
                input=json.dumps(event),
                capture_output=True,
                text=True,
                timeout=30,
                env={**os.environ, "CLAUDE_PROJECT_DIR": str(self.root)},
            ).stdout

        out = json.loads(run(self.event("WebSearch", query="x")))
        self.assertEqual(out["hookSpecificOutput"]["hookEventName"], "PreToolUse")
        self.assertEqual(out["hookSpecificOutput"]["permissionDecision"], "allow")
        self.assertEqual(run(self.event("Bash", command="sci sign draft")), "")  # no answer
        proc = subprocess.run(
            [sys.executable, str(HOOK)],
            input="not json",
            capture_output=True,
            text=True,
            timeout=30,
        )
        self.assertEqual((proc.returncode, proc.stdout), (0, ""))

    def test_log_records_agent_names(self) -> None:
        log = self.root / "hook.log"
        with mock.patch.dict(os.environ, {"SCISCAPE_HOOK_LOG": str(log)}):
            hook.log(self.event("WebFetch", url="https://a"))
        self.assertEqual(json.loads(log.read_text())["agent_type"], "sci:researcher")


if __name__ == "__main__":
    unittest.main()
