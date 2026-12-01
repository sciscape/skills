"""Live checks against sciscape.io. Run with SCISCAPE_LIVE=1.

These catch a site change that would stop the plugin finding the prompt, and
drift between the live pages and the offline test fixtures.
"""

from __future__ import annotations

import os
import re
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
PLUGIN = REPO / "plugins" / "sci"
FIXTURES = REPO / "tests" / "fixtures"
sys.path.insert(0, str(PLUGIN / "scripts"))
sys.path.insert(0, str(REPO / ".github" / "scripts"))
import sciscape  # noqa: E402
from live import FIXTURE_CAMPAIGN  # noqa: E402

pytestmark = pytest.mark.skipif(
    os.environ.get("SCISCAPE_LIVE") != "1", reason="set SCISCAPE_LIVE=1 to run against sciscape.io"
)


@pytest.fixture(scope="module")
def agents_md() -> str:
    os.environ.pop("SCISCAPE_ORIGIN", None)  # always the real site
    return sciscape.fetch(sciscape.origin() + "/AGENTS.md")


def test_plain_prompt(agents_md: str) -> None:
    prompt = sciscape.prompt_from_agents_md(agents_md)
    assert prompt.startswith("You are a researcher using SCI.")
    assert "{{RESEARCHER_PROMPT}}" not in prompt


def test_campaign_prompt(agents_md: str) -> None:
    page = sciscape.fetch(sciscape.origin() + "/campaigns")
    match = re.search(r'href="/p/([0-9a-f]{64})"', page)
    assert match is not None, "no campaign link on /campaigns"
    prompt, digest = sciscape.campaign_prompt(match.group(1)[:12])
    assert digest == match.group(1)
    assert "Help me contribute one result to this campaign." in prompt
    assert f"sci:sha256:{digest}" in prompt


def test_every_linked_guide_is_known_and_served(agents_md: str) -> None:
    links = re.findall(r"\]\((?:https://sciscape\.io)?(/md/[^)#\s]+\.md)", agents_md, re.I)
    known = set(sciscape.GUIDES.values())
    assert links, "found no guide links in /AGENTS.md"
    assert set(links) <= known, f"guides the plugin does not know: {set(links) - known}"
    for path in sorted(known):
        assert sciscape.fetch(sciscape.origin() + path).strip(), path


def test_fixtures_match_the_live_site(agents_md: str) -> None:
    """If this fails, run `python .github/scripts/live.py refresh-fixtures`."""
    fixture_md = (FIXTURES / "AGENTS.md").read_text(encoding="utf-8")
    assert sciscape.prompt_from_agents_md(agents_md) == sciscape.prompt_from_agents_md(fixture_md)
    live = sciscape.campaign_prompt(FIXTURE_CAMPAIGN)[0]
    assert live == (FIXTURES / "campaign_prompt.txt").read_text(encoding="utf-8")
