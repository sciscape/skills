#!/usr/bin/env python3
"""Helpers for the Live site workflow (.github/workflows/live.yml).

Commands:
  wait SHA          wait until sciscape.io serves the sciscape commit SHA
  failed REPORT     print the tests that failed in a pytest JUnit XML report
  refresh-fixtures  copy the live prompt pages into tests/fixtures
"""

from __future__ import annotations

import argparse
import html
import json
import os
import re
import sys
import time
import xml.etree.ElementTree as ET
from collections.abc import Callable
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "plugins" / "sci" / "scripts"))
import sciscape  # noqa: E402

COMMIT = re.compile(r"[0-9a-f]{40}")
FIXTURES = REPO / "tests" / "fixtures"
# The campaign the fixtures copy. tests/test_live.py compares the same one.
FIXTURE_CAMPAIGN = "eea431f0a6a19dfae4ce3c15b8d50170c617e596c8ddf97c25bbafcd0631c0aa"
# The <pre> elements a campaign page offers the copy prompt in.
_PROMPT_PRE = re.compile(
    r'(<pre class="(?:contribution-prompt-text|research-launch-box)"[^>]*>)(.*?)(</pre>)', re.S
)


def served_commit() -> str | None:
    """Return the sciscape commit sciscape.io serves, or None if unreadable."""
    try:
        version = json.loads(sciscape.fetch(sciscape.origin() + "/api/version"))
    except (sciscape.PluginError, ValueError):
        return None
    commit = version.get("commit") if isinstance(version, dict) else None
    return commit if isinstance(commit, str) else None


def wait(
    sha: str,
    *,
    timeout: float = 300.0,
    delay: float = 10.0,
    served: Callable[[], str | None] = served_commit,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
) -> bool:
    """Poll until sciscape.io serves `sha`. Return False if it never does.

    A later deploy can replace `sha` before this sees it, and a hand-typed
    `sha` can be unusable, so neither is an error: both print a warning and
    the checks then run against the site as it is.

    `timeout` bounds the whole wait in seconds, however slowly the site
    answers; one last check can overrun it by a single request.
    """
    sha = sha.strip().lower()
    if not COMMIT.fullmatch(sha):
        print(
            f"::warning::{sha!r} is not a full commit SHA; checking the site as it is.",
            flush=True,
        )
        return False
    deadline = clock() + timeout
    while True:
        current = served()
        if current == sha:
            print(f"sciscape.io serves {sha}.", flush=True)
            return True
        left = deadline - clock()
        if left <= 0:
            break
        print(
            f"sciscape.io serves {current or 'no readable version'}; "
            f"waiting up to {left:.0f}s more for {sha}.",
            flush=True,
        )
        sleep(min(delay, left))
    print(
        f"::warning::sciscape.io did not serve {sha} within {timeout:.0f}s; "
        "checking the site as it is.",
        flush=True,
    )
    return False


def failed(report: Path) -> list[str]:
    """Return the names of failed or errored tests, or [] if there is no report."""
    try:
        root = ET.parse(report).getroot()
    except (OSError, ET.ParseError):
        return []
    return [
        case.get("name", "?")
        for case in root.iter("testcase")
        if case.find("failure") is not None or case.find("error") is not None
    ]


def _read(path: Path) -> str:
    """Read a fixture without newline translation: fixtures copy the site's bytes."""
    return path.read_bytes().decode("utf-8")


def refresh_fixtures(fixtures: Path = FIXTURES) -> list[str]:
    """Copy the live prompt pages into `fixtures` and return the changed file names.

    AGENTS.md is copied whole. campaign.html is a trimmed page, so only the
    prompt inside it is replaced. REVIEW.md and VOTING.md are stand-ins the
    tests compare byte for byte, not copies, so they are left alone.
    """
    agents_md = sciscape.fetch(sciscape.origin() + sciscape.GUIDES["agents"])
    prompt = sciscape.campaign_prompt(FIXTURE_CAMPAIGN)[0]
    escaped = html.escape(prompt, quote=False).replace('"', "&quot;")
    # A <pre> drops one newline right after its start tag, so a prompt that
    # starts with one needs a second to keep it.
    lead = "\n" if prompt.startswith("\n") else ""
    page, count = _PROMPT_PRE.subn(
        lambda match: match[1] + lead + escaped + match[3],
        _read(fixtures / "campaign.html"),
    )
    if not count:
        raise SystemExit("tests/fixtures/campaign.html has no prompt <pre> to replace")
    changed = []
    for name, text in {
        "AGENTS.md": agents_md,
        "campaign_prompt.txt": prompt,
        "campaign.html": page,
    }.items():
        path = fixtures / name
        if _read(path) != text:
            path.write_bytes(text.encode("utf-8"))
            changed.append(name)
    return changed


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("wait").add_argument("sha")
    commands.add_parser("failed").add_argument("report", type=Path)
    commands.add_parser("refresh-fixtures")
    args = parser.parse_args(argv)
    if args.command == "wait":
        wait(args.sha)
    elif args.command == "failed":
        for name in failed(args.report):
            print(name)
    else:
        os.environ.pop("SCISCAPE_ORIGIN", None)  # always the real site
        for name in refresh_fixtures():
            print(f"updated tests/fixtures/{name}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
