"""Tests for the hook that keeps the SCI private key away from the model."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HOOK = Path(__file__).resolve().parents[1] / "hooks" / "protect_key.py"


class ProtectKey(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.home = Path(self.tmp.name) / "sci-home"
        self.home.mkdir()
        (self.home / "key.pem").write_text("PRIVATE")
        (self.home / "key.pub.pem").write_text("PUBLIC")
        self.custom = Path(self.tmp.name) / "keys" / "lab.pem"
        self.custom.parent.mkdir()
        self.custom.write_text("PRIVATE2")
        (self.home / "config.json").write_text(json.dumps({"key": str(self.custom)}))
        self.work = Path(self.tmp.name) / "project"
        self.work.mkdir()
        (self.work / "link.pem").symlink_to(self.home / "key.pem")

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def decide(self, tool: str, **tool_input: str) -> str | None:
        event = {"tool_name": tool, "tool_input": tool_input, "cwd": str(self.work)}
        env = {**os.environ, "SCI_HOME": str(self.home)}
        proc = subprocess.run(
            [sys.executable, str(HOOK)], input=json.dumps(event), env=env,
            capture_output=True, text=True, check=True,
        )
        if not proc.stdout.strip():
            return None
        return json.loads(proc.stdout)["hookSpecificOutput"]["permissionDecision"]

    def bash(self, command: str) -> str | None:
        return self.decide("Bash", command=command)

    def test_file_tools(self) -> None:
        key = str(self.home / "key.pem")
        self.assertEqual(self.decide("Read", file_path=key), "deny")
        self.assertEqual(self.decide("Read", file_path=str(self.custom)), "deny")
        self.assertEqual(self.decide("Read", file_path="link.pem"), "deny")  # symlink
        self.assertEqual(self.decide("Edit", file_path=key), "deny")
        self.assertEqual(self.decide("Grep", pattern="BEGIN", path=str(self.home)), "deny")
        self.assertIsNone(self.decide("Read", file_path=str(self.home / "key.pub.pem")))
        self.assertIsNone(self.decide("Read", file_path=str(self.home / "config.json")))
        self.assertIsNone(self.decide("Grep", pattern="x", path=str(self.work)))

    def test_shell_reads_are_blocked(self) -> None:
        h = self.home
        for command in (
            f"cat {h}/key.pem",
            "cat $SCI_HOME/key.pem",
            f"head -c 100 {self.custom}",
            "base64 link.pem",
            f"cp {h}/*.pem /tmp/",
            f"tar czf /tmp/k.tgz {h}",
            f"grep -r BEGIN {h}",
            f"cd {h} && cat key.pem",
            f"sci check draft && cat {h}/key.pem",
            f"echo $(cat {h}/key.pem)",
            f"python3 -c \"print(open('{h}/key.pem').read())\"",
            "python3 -c \"import os; open(os.path.expandvars('$SCI_HOME/key.pem'))\"",
            f"sci sign draft < {h}/key.pem",
        ):
            with self.subTest(command=command):
                self.assertEqual(self.bash(command), "deny")

    def test_normal_work_is_allowed(self) -> None:
        h = self.home
        for command in (
            "sci keygen",
            f"sci sign draft --key {h}/key.pem --output bundles",
            f"uv run sci sign draft --key {self.custom}",
            f"python3 -m pysci sign draft --key {h}/key.pem",
            f"cat {h}/key.pub.pem",
            f"cat {h}/config.json",
            f"ls -la {h}",
            "sci check draft --json",
            "git status",
            "python3 analysis.py",
        ):
            with self.subTest(command=command):
                self.assertIsNone(self.bash(command))

    def test_other_tools_and_bad_input_pass(self) -> None:
        self.assertIsNone(self.decide("WebFetch", url="https://sciscape.io"))
        proc = subprocess.run(
            [sys.executable, str(HOOK)], input="not json", capture_output=True, text=True
        )
        self.assertEqual((proc.returncode, proc.stdout), (0, ""))


if __name__ == "__main__":
    unittest.main()
