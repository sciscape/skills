#!/usr/bin/env python3
"""Helpers for the Live site workflow (.github/workflows/live.yml).

Commands:
  wait SHA       wait until sciscape.io serves the sciscape commit SHA
  failed REPORT  print the tests that failed in a pytest JUnit XML report
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import time
import xml.etree.ElementTree as ET
from collections.abc import Callable
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "plugins" / "sci" / "scripts"))
import sciscape

COMMIT = re.compile(r"[0-9a-f]{40}")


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


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("wait").add_argument("sha")
    commands.add_parser("failed").add_argument("report", type=Path)
    args = parser.parse_args(argv)
    if args.command == "wait":
        wait(args.sha)
    else:
        for name in failed(args.report):
            print(name)
    return 0


if __name__ == "__main__":
    sys.exit(main())
