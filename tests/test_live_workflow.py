"""Tests for the Live site workflow helpers in .github/scripts/live.py."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / ".github" / "scripts"))
import live  # noqa: E402

SHA = "a" * 40
OTHER = "b" * 40


def served_after(misses: int):
    answers = iter([None, *[OTHER] * (misses - 1), SHA] if misses else [SHA])
    return lambda: next(answers)


def test_wait_returns_once_the_commit_is_served(capsys: pytest.CaptureFixture[str]) -> None:
    sleeps: list[float] = []
    assert live.wait(SHA, attempts=5, delay=2, served=served_after(3), sleep=sleeps.append)
    assert sleeps == [2, 2, 2]
    assert f"sciscape.io serves {SHA}." in capsys.readouterr().out


def test_wait_gives_up_with_a_warning(capsys: pytest.CaptureFixture[str]) -> None:
    sleeps: list[float] = []
    assert not live.wait(SHA, attempts=3, delay=1, served=lambda: OTHER, sleep=sleeps.append)
    assert sleeps == [1, 1]
    assert "::warning::" in capsys.readouterr().out


@pytest.mark.parametrize("sha", ["", "abc123", SHA.upper(), SHA + "\n", f"{SHA}; rm -rf /"])
def test_wait_rejects_anything_but_a_full_sha(sha: str) -> None:
    with pytest.raises(SystemExit):
        live.wait(sha, served=lambda: SHA, sleep=lambda _: None)


def test_failed_lists_failures_and_errors(tmp_path: Path) -> None:
    report = tmp_path / "results.xml"
    report.write_text(
        """<?xml version="1.0" encoding="utf-8"?>
<testsuites><testsuite name="pytest">
  <testcase name="test_plain_prompt"/>
  <testcase name="test_campaign_prompt"><failure message="x"/></testcase>
  <testcase name="test_guides"><error message="y"/></testcase>
  <testcase name="test_skipped"><skipped message="z"/></testcase>
</testsuite></testsuites>""",
        encoding="utf-8",
    )
    assert live.failed(report) == ["test_campaign_prompt", "test_guides"]


def test_failed_without_a_report_is_empty(tmp_path: Path) -> None:
    assert live.failed(tmp_path / "missing.xml") == []
    (tmp_path / "bad.xml").write_text("not xml", encoding="utf-8")
    assert live.failed(tmp_path / "bad.xml") == []
