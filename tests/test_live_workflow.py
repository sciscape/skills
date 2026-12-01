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


class Clock:
    """A clock that only advances when `sleep` or a slow `served` moves it."""

    def __init__(self) -> None:
        self.now = 0.0
        self.sleeps: list[float] = []

    def __call__(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds


def served_after(misses: int):
    answers = iter([None, *[OTHER] * (misses - 1), SHA] if misses else [SHA])
    return lambda: next(answers)


def test_wait_returns_once_the_commit_is_served(capsys: pytest.CaptureFixture[str]) -> None:
    clock = Clock()
    assert live.wait(
        SHA, timeout=60, delay=2, served=served_after(3), sleep=clock.sleep, clock=clock
    )
    assert clock.sleeps == [2, 2, 2]
    assert f"sciscape.io serves {SHA}." in capsys.readouterr().out


def test_wait_gives_up_with_a_warning(capsys: pytest.CaptureFixture[str]) -> None:
    clock = Clock()
    assert not live.wait(
        SHA, timeout=5, delay=2, served=lambda: OTHER, sleep=clock.sleep, clock=clock
    )
    assert clock.sleeps == [2, 2, 1]
    assert "::warning::" in capsys.readouterr().out


def test_wait_is_bounded_when_the_site_hangs() -> None:
    clock = Clock()
    calls = 0

    def hanging() -> None:
        nonlocal calls
        calls += 1
        clock.now += 30  # each request runs into the fetch timeout

    assert not live.wait(SHA, timeout=300, delay=10, served=hanging, sleep=clock.sleep, clock=clock)
    assert clock.now <= 300 + 30
    assert calls < 15


@pytest.mark.parametrize("sha", [SHA.upper(), f"  {SHA}\n", f"{SHA.upper()} "])
def test_wait_accepts_a_sha_in_any_case_or_padding(sha: str) -> None:
    assert live.wait(sha, served=lambda: SHA, sleep=lambda _: None)


@pytest.mark.parametrize("sha", ["", "abc123", "g" * 40, f"{SHA}; rm -rf /"])
def test_wait_skips_an_unusable_sha_with_a_warning(
    sha: str, capsys: pytest.CaptureFixture[str]
) -> None:
    def never() -> str:
        raise AssertionError("the site must not be polled for an unusable SHA")

    assert not live.wait(sha, served=never, sleep=lambda _: None)
    assert "::warning::" in capsys.readouterr().out


def test_main_wait_succeeds_for_an_unusable_sha() -> None:
    assert live.main(["wait", "abc123"]) == 0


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
