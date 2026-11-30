"""Live checks against sciscape.io. Run with SCISCAPE_LIVE=1.

These catch a site change that would stop the plugin finding the prompt, and
drift between the live pages and the offline test fixtures.
"""

from __future__ import annotations

import os
import re
import sys
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
PLUGIN = REPO / "plugins" / "sci"
FIXTURES = REPO / "tests" / "fixtures"
sys.path.insert(0, str(PLUGIN / "scripts"))
import sciscape  # noqa: E402

LIVE = os.environ.get("SCISCAPE_LIVE") == "1"
FIXTURE_CAMPAIGN = "eea431f0a6a19dfae4ce3c15b8d50170c617e596c8ddf97c25bbafcd0631c0aa"


@unittest.skipUnless(LIVE, "set SCISCAPE_LIVE=1 to run against sciscape.io")
class Live(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        os.environ.pop("SCISCAPE_ORIGIN", None)  # always the real site
        cls.agents_md = sciscape.fetch(sciscape.origin() + "/AGENTS.md")

    def test_plain_prompt(self) -> None:
        prompt = sciscape.prompt_from_agents_md(self.agents_md)
        self.assertTrue(prompt.startswith("You are a researcher using SCI."))
        self.assertNotIn("{{RESEARCHER_PROMPT}}", prompt)

    def test_campaign_prompt(self) -> None:
        page = sciscape.fetch(sciscape.origin() + "/campaigns")
        match = re.search(r'href="/p/([0-9a-f]{64})"', page)
        assert match is not None, "no campaign link on /campaigns"
        prompt, digest = sciscape.campaign_prompt(match.group(1)[:12])
        self.assertEqual(digest, match.group(1))
        self.assertIn("Help me contribute one result to this campaign.", prompt)
        self.assertIn(f"sci:sha256:{digest}", prompt)

    def test_every_linked_guide_is_known_and_served(self) -> None:
        links = re.findall(r"\]\((?:https://sciscape\.io)?(/md/[^)#\s]+\.md)", self.agents_md, re.I)
        known = set(sciscape.GUIDES.values())
        self.assertTrue(links, "found no guide links in /AGENTS.md")
        self.assertLessEqual(
            set(links), known, f"guides the plugin does not know: {set(links) - known}"
        )
        for path in sorted(known):
            self.assertTrue(sciscape.fetch(sciscape.origin() + path).strip(), path)

    def test_fixtures_match_the_live_site(self) -> None:
        """If this fails, refresh tests/fixtures from the live pages."""
        self.assertEqual(
            sciscape.prompt_from_agents_md(self.agents_md),
            sciscape.prompt_from_agents_md((FIXTURES / "AGENTS.md").read_text(encoding="utf-8")),
        )
        live = sciscape.campaign_prompt(FIXTURE_CAMPAIGN)[0]
        self.assertEqual(live, (FIXTURES / "campaign_prompt.txt").read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
