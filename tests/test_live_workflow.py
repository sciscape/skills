"""Tests for the Live site workflow helpers in .github/scripts/live.py."""

from __future__ import annotations

import shutil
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


# --- refresh-fixtures ---------------------------------------------------------

FIXTURES = REPO / "tests" / "fixtures"
NEW_PROMPT = 'You are a researcher using SCI. Ask "why?" & check <every> claim.\nSecond line.'


@pytest.fixture
def fixtures(tmp_path: Path) -> Path:
    copy = tmp_path / "fixtures"
    shutil.copytree(FIXTURES, copy)
    return copy


def fake_site(monkeypatch: pytest.MonkeyPatch, agents_md: str, prompt: str) -> None:
    monkeypatch.setattr(live.sciscape, "fetch", lambda url: agents_md)
    monkeypatch.setattr(live.sciscape, "campaign_prompt", lambda campaign: (prompt, campaign))


def test_refresh_without_changes_writes_nothing(
    fixtures: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake_site(
        monkeypatch,
        (FIXTURES / "AGENTS.md").read_text(encoding="utf-8"),
        (FIXTURES / "campaign_prompt.txt").read_text(encoding="utf-8"),
    )
    assert live.refresh_fixtures(fixtures) == []


def test_refresh_copies_a_changed_prompt(fixtures: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    before = (fixtures / "campaign.html").read_text(encoding="utf-8")
    fake_site(monkeypatch, "# New AGENTS.md\n", NEW_PROMPT)
    assert live.refresh_fixtures(fixtures) == ["AGENTS.md", "campaign_prompt.txt", "campaign.html"]
    assert (fixtures / "AGENTS.md").read_text(encoding="utf-8") == "# New AGENTS.md\n"
    assert (fixtures / "campaign_prompt.txt").read_text(encoding="utf-8") == NEW_PROMPT
    page = (fixtures / "campaign.html").read_text(encoding="utf-8")
    # Every prompt box changes, the rest of the trimmed page does not.
    assert live.sciscape.prompt_from_campaign_page(page) == NEW_PROMPT
    boxes = len(live._PROMPT_PRE.findall(before))
    assert boxes > 1
    assert page.count("Ask &quot;why?&quot; &amp; check &lt;every&gt; claim.") == boxes
    assert live._PROMPT_PRE.sub("", page) == live._PROMPT_PRE.sub("", before)
    for name in ("REVIEW.md", "VOTING.md"):
        assert (fixtures / name).read_bytes() == (FIXTURES / name).read_bytes()


def test_refresh_needs_a_prompt_box(fixtures: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (fixtures / "campaign.html").write_text("<html></html>", encoding="utf-8")
    fake_site(monkeypatch, "# AGENTS.md\n", NEW_PROMPT)
    with pytest.raises(SystemExit):
        live.refresh_fixtures(fixtures)
