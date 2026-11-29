"""Live checks against sciscape.io. Run with SCISCAPE_LIVE=1.

These catch a page layout change that would stop the plugin finding the prompt.
"""

from __future__ import annotations

import os
import re
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import sciscape  # noqa: E402

LIVE = os.environ.get("SCISCAPE_LIVE") == "1"


@unittest.skipUnless(LIVE, "set SCISCAPE_LIVE=1 to run against sciscape.io")
class Live(unittest.TestCase):
    def test_plain_prompt(self) -> None:
        prompt = sciscape.researcher_prompt(None)
        self.assertTrue(prompt.startswith("You are a researcher using SCI."))
        self.assertNotIn("{{RESEARCHER_PROMPT}}", prompt)

    def test_campaign_prompt(self) -> None:
        page = sciscape.fetch(sciscape.origin() + "/campaigns")
        match = re.search(r'href="/p/([0-9a-f]{64})"', page)
        self.assertIsNotNone(match, "no campaign link on /campaigns")
        prompt = sciscape.researcher_prompt(match.group(1))
        self.assertIn("Help me contribute one result to this campaign.", prompt)
        self.assertIn(f"sci:sha256:{match.group(1)}", prompt)

    def test_every_linked_guide_is_known_and_served(self) -> None:
        agents_md = sciscape.fetch(sciscape.origin() + "/AGENTS.md")
        linked = set(re.findall(r"\]\((/md/[A-Z_]+\.md)", agents_md))
        known = set(sciscape.GUIDES.values())
        self.assertLessEqual(linked, known, f"guides the plugin does not know: {linked - known}")
        for path in sorted(known):
            self.assertTrue(sciscape.fetch(sciscape.origin() + path).strip(), path)


if __name__ == "__main__":
    unittest.main()
