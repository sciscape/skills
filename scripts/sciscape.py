#!/usr/bin/env python3
"""Plumbing for the sciscape Claude Code plugin.

This script never writes research instructions of its own. It fetches the
researcher prompt and the agent guides from sciscape.io, exactly as a person
would copy them, and saves them where agents can read them unchanged.

Commands:
  preflight                      check for the sci CLI
  prompt   [--campaign D] [--question Q]   print the full researcher prompt
  start    [--agents N] [--campaign D] [--question Q]   create run folders
  claim                          give a starting researcher its run (injected)
  reopen   RUN                   let a new researcher claim an existing run
  guide-text NAME                print a guide with its Source line
  review   RUN                   prepare a review folder and task line for a run's draft
  status                         list run folders and their drafts

Standard library only. Python 3.11 or later.
"""

from __future__ import annotations

import argparse
import datetime as dt
import html.parser
import json
import os
import re
import shutil
import subprocess
import sys
import urllib.error
import urllib.request
from pathlib import Path

PLUGIN_VERSION = "0.1.0"
DEFAULT_ORIGIN = "https://sciscape.io"
MIN_SCI_VERSION = (0, 3, 0)
RUNS_DIR = "sci-runs"
PROMPT_FILE = "prompt.txt"
RUN_FILE = "run.json"
# Run claim markers. A new run is "pending" until a researcher agent claims it.
PENDING = "pending"
CLAIMED = "claimed"
ABANDONED = "abandoned"
TASK_FILE = "task.txt"

# Agent guides served by sciscape.io. Keys are the names skills pass in.
GUIDES = {
    "agents": "/AGENTS.md",
    "publishing": "/md/PUBLISHING.md",
    "review": "/md/REVIEW.md",
    "campaigns": "/md/CAMPAIGNS.md",
    "voting": "/md/VOTING.md",
}


class PluginError(Exception):
    """A failure the user must see. The plugin never falls back to old text."""


def origin() -> str:
    return os.environ.get("SCISCAPE_ORIGIN", DEFAULT_ORIGIN).rstrip("/")


# --- fetching ---------------------------------------------------------------


def fetch(url: str) -> str:
    request = urllib.request.Request(
        url, headers={"User-Agent": f"sciscape-claude-plugin/{PLUGIN_VERSION}"}
    )
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            return response.read().decode("utf-8")
    except urllib.error.HTTPError as exc:
        raise PluginError(f"{url} returned HTTP {exc.code}") from exc
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise PluginError(f"could not fetch {url}: {exc}") from exc


# --- prompt extraction ------------------------------------------------------

_TEMPLATE_HEADING = re.compile(r"^## Researcher prompt template[ \t]*$", re.M)
_FENCE = re.compile(r"^```[a-z]*[ \t]*\n(.*?)\n```[ \t]*$", re.M | re.S)


def prompt_from_agents_md(agents_md: str) -> str:
    """Return the researcher prompt exactly as /AGENTS.md shows it."""
    headings = list(_TEMPLATE_HEADING.finditer(agents_md))
    if len(headings) != 1:
        raise PluginError(
            f"expected one 'Researcher prompt template' section in /AGENTS.md, "
            f"found {len(headings)}; the page layout may have changed"
        )
    rest = agents_md[headings[0].end() :]
    next_heading = re.search(r"^## ", rest, re.M)
    section = rest[: next_heading.start()] if next_heading else rest
    fences = _FENCE.findall(section)
    if len(fences) != 1 or not fences[0].strip():
        raise PluginError(
            "could not find exactly one prompt block under 'Researcher prompt "
            "template' in /AGENTS.md; the page layout may have changed"
        )
    return fences[0]


class _CopyPromptParser(html.parser.HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.prompts: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag != "button":
            return
        for name, value in attrs:
            if name == "data-copy-prompt" and value:
                self.prompts.append(value)


def prompt_from_campaign_page(page: str) -> str:
    """Return the Copy contribution prompt from a campaign page."""
    parser = _CopyPromptParser()
    parser.feed(page)
    distinct = list(dict.fromkeys(parser.prompts))
    if not distinct:
        raise PluginError(
            "no Copy contribution prompt on that page; check that it is a campaign"
        )
    if len(distinct) > 1:
        raise PluginError(
            f"found {len(distinct)} different copy prompts on the campaign page; "
            "the page layout may have changed"
        )
    return distinct[0]


def campaign_id(value: str) -> str:
    """Accept a digest, sha256:<d>, sci:sha256:<d>, or a /p/<d> URL."""
    match = re.search(r"(?<![0-9a-f])([0-9a-f]{8,64})(?![0-9a-f])", value.strip().lower())
    if not match:
        raise PluginError(f"not a campaign digest or URL: {value!r}")
    return match.group(1)


def researcher_prompt(campaign: str | None) -> str:
    base = origin()
    if campaign:
        return prompt_from_campaign_page(fetch(f"{base}/p/{campaign_id(campaign)}"))
    return prompt_from_agents_md(fetch(base + GUIDES["agents"]))


def with_source(path: str, text: str) -> str:
    return f"Source: {origin()}{path}\n\n{text}"


def assemble(prompt: str, question: str | None, agents_md: str) -> str:
    """Prompt verbatim, then the question as typed after pasting, then AGENTS.md."""
    parts = [prompt.rstrip("\n")]
    if question and question.strip():
        parts.append(question.strip())
    parts.append(with_source(GUIDES["agents"], agents_md).rstrip("\n"))
    return "\n\n".join(parts) + "\n"


def full_prompt(campaign: str | None, question: str | None) -> str:
    agents_md = fetch(origin() + GUIDES["agents"])
    if campaign:
        prompt = researcher_prompt(campaign)
    else:
        prompt = prompt_from_agents_md(agents_md)
    return assemble(prompt, question, agents_md)


# --- run folders ------------------------------------------------------------


def run_dirs(root: Path) -> list[Path]:
    if not root.is_dir():
        return []
    runs = [p for p in root.iterdir() if p.is_dir() and p.name.isdigit()]
    return sorted(runs, key=lambda p: int(p.name))


def new_run(root: Path, record: dict[str, object], prompt: str) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    existing = run_dirs(root)
    number = int(existing[-1].name) + 1 if existing else 1
    while True:
        path = root / str(number)
        try:
            path.mkdir()
            break
        except FileExistsError:
            number += 1
    (path / PROMPT_FILE).write_text(prompt, encoding="utf-8")
    record = {"run": number, **record}
    (path / RUN_FILE).write_text(json.dumps(record, indent=2) + "\n", encoding="utf-8")
    (path / PENDING).touch()
    return path.resolve()


# --- sci CLI ----------------------------------------------------------------


def sci_version(sci: str) -> tuple[int, ...] | None:
    try:
        out = subprocess.run(
            [sci, "--version"], capture_output=True, text=True, timeout=30
        ).stdout
    except (OSError, subprocess.TimeoutExpired):
        return None
    match = re.search(r"sci (\d+)\.(\d+)\.(\d+)", out)
    return tuple(int(x) for x in match.groups()) if match else None


def sci_check(sci: str, draft: Path) -> dict[str, object]:
    try:
        proc = subprocess.run(
            [sci, "check", str(draft), "--json"], capture_output=True, text=True, timeout=120
        )
        data = json.loads(proc.stdout)
    except (OSError, subprocess.TimeoutExpired, json.JSONDecodeError):
        return {"check": "not run"}
    return {
        "check": data.get("status", "unknown"),
        "errors": len(data.get("errors") or []),
        "warnings": len(data.get("warnings") or []),
    }


# --- commands ---------------------------------------------------------------


def cmd_preflight(_: argparse.Namespace) -> dict[str, object]:
    sci = shutil.which("sci")
    version = sci_version(sci) if sci else None
    minimum = ".".join(map(str, MIN_SCI_VERSION))
    result: dict[str, object] = {
        "sci": sci,
        "sci_version": ".".join(map(str, version)) if version else None,
        "min_version": minimum,
        "uv": shutil.which("uv"),
        "python": sys.version.split()[0],
    }
    if not sci:
        result["ok"] = False
        result["fix"] = "uv tool install sci-protocol" if result["uv"] else "pip install sci-protocol"
    elif version is None or version < MIN_SCI_VERSION:
        result["ok"] = False
        result["fix"] = (
            "uv tool upgrade sci-protocol" if result["uv"] else "pip install -U sci-protocol"
        )
    else:
        result["ok"] = True
    return result


def cmd_prompt(args: argparse.Namespace) -> str:
    return full_prompt(args.campaign, args.question)


def cmd_start(args: argparse.Namespace) -> dict[str, object]:
    if args.agents < 1:
        raise PluginError("--agents must be at least 1")
    prompt = full_prompt(args.campaign, args.question)
    record: dict[str, object] = {
        "kind": "research",
        "created": _now(),
        "origin": origin(),
        "campaign": campaign_id(args.campaign) if args.campaign else None,
        "question": args.question or None,
        "plugin_version": PLUGIN_VERSION,
    }
    root = Path(args.root)
    abandoned = abandon_pending(root)
    runs = [str(new_run(root, record, prompt)) for _ in range(args.agents)]
    return {
        "runs": runs,
        "prompt_file": PROMPT_FILE,
        "prompt_chars": len(prompt),
        "abandoned": abandoned,
    }


def abandon_pending(root: Path) -> list[int]:
    """Runs from an earlier dispatch whose agent never started are not claimable."""
    abandoned = []
    for run in run_dirs(root):
        try:
            os.replace(run / PENDING, run / ABANDONED)
        except FileNotFoundError:
            continue
        abandoned.append(int(run.name))
    return abandoned


def claim(root: Path) -> Path | None:
    """Atomically take the lowest pending run. Safe for agents starting at once."""
    for run in run_dirs(root):
        try:
            os.replace(run / PENDING, run / CLAIMED)
        except FileNotFoundError:
            continue
        (run / CLAIMED).write_text(_now() + "\n", encoding="utf-8")
        return run.resolve()
    return None


def cmd_claim(args: argparse.Namespace) -> str:
    root = Path(args.root)
    run = claim(root)
    if run is None:
        return (
            f"No sciscape run is waiting to start in {root.resolve()}. Tell the user "
            "to start research with /sciscape:research, and do nothing else.\n"
        )
    prompt = (run / PROMPT_FILE).read_text(encoding="utf-8")
    return (
        f"Run folder: {run}\n\n"
        "The message below is the user's message to you, exactly as pasted:\n\n"
        f"{prompt}"
    )


def cmd_reopen(args: argparse.Namespace) -> dict[str, object]:
    root = Path(args.root)
    run = root / args.run if args.run.isdigit() else Path(args.run)
    if not (run / PROMPT_FILE).is_file():
        raise PluginError(f"no sciscape run at {run}")
    (run / ABANDONED).unlink(missing_ok=True)
    (run / PENDING).touch()
    return {"run": str(run.resolve()), "pending": True}


def _now() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")


def cmd_guide_text(args: argparse.Namespace) -> str:
    """Print a Source line and the guide text, for injection into a skill."""
    path = GUIDES[args.name]
    return with_source(path, fetch(origin() + path))


def resolve_run(value: str, root: Path) -> Path:
    path = root / value if value.isdigit() else Path(value)
    if path.name == "draft":
        path = path.parent
    if not (path / "draft" / "sci.json").is_file():
        raise PluginError(f"no draft at {path / 'draft'} (expected draft/sci.json)")
    return path.resolve()


def cmd_review(args: argparse.Namespace) -> dict[str, object]:
    run = resolve_run(args.run, Path(args.root))
    number = 1
    while (run / review_dir_name(number)).exists():
        number += 1
    review_dir = run / review_dir_name(number)
    review_dir.mkdir()
    task = (
        f"Review the unsigned SCI draft at {run / 'draft'}. "
        f"Write your review files in {review_dir}/."
    )
    task_file = review_dir / TASK_FILE
    task_file.write_text(task + "\n", encoding="utf-8")
    return {
        "run": str(run),
        "draft": str(run / "draft"),
        "review_dir": str(review_dir),
        "task": task,
        "task_file": str(task_file),
        "review_number": number,
    }


def review_dir_name(number: int) -> str:
    return "review" if number == 1 else f"review-{number}"


def _title(draft: Path) -> str | None:
    try:
        data = json.loads((draft / "sci.json").read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    title = data.get("title") if isinstance(data, dict) else None
    return title if isinstance(title, str) else None


def _reviews(run: Path) -> list[dict[str, object]]:
    reviews = []
    for review in sorted(run.glob("review*")):
        if not review.is_dir() or not any(review.glob("report.*")):
            continue
        info: dict[str, object] = {"report": str(review)}
        try:
            data = json.loads((review / "report.json").read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            data = None
        if isinstance(data, dict):
            for key in ("verdict", "disposition"):
                if isinstance(data.get(key), str):
                    info["verdict"] = data[key]
                    break
        reviews.append(info)
    return reviews


def cmd_status(args: argparse.Namespace) -> dict[str, object]:
    sci = shutil.which("sci")
    rows = []
    for run in run_dirs(Path(args.root)):
        try:
            record = json.loads((run / RUN_FILE).read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            record = {}
        draft = run / "draft"
        row: dict[str, object] = {
            "run": int(run.name),
            "path": str(run.resolve()),
            "kind": record.get("kind"),
            "question": record.get("question"),
            "campaign": record.get("campaign"),
        }
        if (draft / "sci.json").is_file():
            row["state"] = "draft"
            row["title"] = _title(draft)
            if args.no_check:
                pass
            elif sci:
                row.update(sci_check(sci, draft))
            else:
                row["check"] = "sci not installed"
        elif (run / PENDING).exists():
            row["state"] = "starting"
        elif (run / ABANDONED).exists() and not (run / CLAIMED).exists():
            row["state"] = "not started"
        else:
            row["state"] = "working"
        reviews = _reviews(run)
        if reviews:
            row["state"] = "reviewed"
            row["reviews"] = reviews
        rows.append(row)
    return {"root": str(Path(args.root).resolve()), "runs": rows}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="sciscape.py", description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("preflight").set_defaults(func=cmd_preflight)

    for name, func in (("prompt", cmd_prompt), ("start", cmd_start)):
        p = sub.add_parser(name)
        p.add_argument("--campaign", help="campaign digest, SCI ID, or /p/ URL")
        p.add_argument("--question", help="your question, appended after the prompt")
        if name == "start":
            p.add_argument("--agents", type=int, default=1)
            p.add_argument("--root", default=RUNS_DIR)
        p.set_defaults(func=func)

    c = sub.add_parser("claim", help="claim the next pending run (for the researcher agent)")
    c.add_argument("--root", default=RUNS_DIR)
    c.set_defaults(func=cmd_claim)

    ro = sub.add_parser("reopen", help="let a new researcher agent claim an existing run")
    ro.add_argument("run", help="run number or path")
    ro.add_argument("--root", default=RUNS_DIR)
    ro.set_defaults(func=cmd_reopen)

    gt = sub.add_parser("guide-text", help="print a guide with its Source line")
    gt.add_argument("name", choices=sorted(GUIDES))
    gt.set_defaults(func=cmd_guide_text)

    r = sub.add_parser("review", help="prepare a review of a run's draft")
    r.add_argument("run", help="run number or path to a run folder or draft")
    r.add_argument("--root", default=RUNS_DIR)
    r.set_defaults(func=cmd_review)

    s = sub.add_parser("status")
    s.add_argument("--root", default=RUNS_DIR)
    s.add_argument("--no-check", action="store_true", help="skip sci check")
    s.set_defaults(func=cmd_status)

    args = parser.parse_args(argv)
    try:
        result = args.func(args)
    except PluginError as exc:
        print(json.dumps({"ok": False, "error": str(exc)}), file=sys.stderr)
        return 1
    if isinstance(result, str):
        sys.stdout.write(result)
    else:
        print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
