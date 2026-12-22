#!/usr/bin/env python3
"""Plumbing for the sciscape Claude Code plugin.

This script never writes research instructions of its own. It fetches the
researcher prompt and the agent guides from sciscape.io, exactly as a person
would copy them, and saves them where agents can read them unchanged.

Commands:
  preflight                      check for the sci CLI
  prompt   [--campaign D] [--question-file F]   print the full researcher prompt
  start    [--agents N] [--campaign D] [--question-file F]   create run folders
  claim                          give a starting researcher its run (injected)
  reopen   RUN                   let a new researcher claim an existing run
  guide-text NAME                print a guide with its Source line
  review   RUN                   prepare a review folder and task line for a run's draft
  status                         list run folders and their drafts
  subagent-message ROLE          the message that starts a researcher or reviewer on a
                                 host without the plugin's agents (Codex)

Run folders live in --root (default ./sci-runs); reviews live beside it in
sci-reviews/. Skills pass an absolute --root so every command agrees.

Standard library only. Python 3.11 or later.
"""

from __future__ import annotations

import argparse
import datetime as dt
import html.parser
import http.client
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import IO

PLUGIN_VERSION = "0.1.0"
DEFAULT_ORIGIN = "https://sciscape.io"
# 0.4.0 adds campaign-scoped search, which campaign prompts rely on.
MIN_SCI_VERSION = (0, 4, 0)
RUNS_DIR = "sci-runs"
REVIEWS_DIR = "sci-reviews"
MIN_PYTHON = (3, 11)
# A pending run older than this was never picked up by an agent.
STALE_SECONDS = 600
PROMPT_FILE = "prompt.txt"
RUN_FILE = "run.json"
# Run claim markers. A new run is "pending" until a researcher agent claims it.
# The pending file holds the time the run became claimable, in nanoseconds.
PENDING = "pending"
CLAIMED = "claimed"
ABANDONED = "abandoned"
TASK_FILE = "task.txt"

# Agent guides served by sciscape.io. Keys are the names skills pass in.
GUIDES = {
    "agents": "/AGENTS.md",
    "publishing": "/md/PUBLISHING.md",
    "review": "/md/REVIEW.md",
    "reviewer": "/md/REVIEWER.md",
    "campaigns": "/md/CAMPAIGNS.md",
    "voting": "/md/VOTING.md",
    "taste": "/md/TASTE.md",
    "landscape": "/md/LANDSCAPE.md",
}


class PluginError(Exception):
    """A failure the user must see. The plugin never falls back to old text."""


def origin() -> str:
    return os.environ.get("SCISCAPE_ORIGIN", DEFAULT_ORIGIN).rstrip("/")


# --- fetching ---------------------------------------------------------------


class _SameOriginRedirects(urllib.request.HTTPRedirectHandler):
    """Follow redirects only within the same scheme and host."""

    def redirect_request(
        self,
        req: urllib.request.Request,
        fp: IO[bytes],
        code: int,
        msg: str,
        headers: http.client.HTTPMessage,
        newurl: str,
    ) -> urllib.request.Request | None:
        old, new = urllib.parse.urlsplit(req.full_url), urllib.parse.urlsplit(newurl)
        if (old.scheme, old.netloc) != (new.scheme, new.netloc):
            raise PluginError(f"{req.full_url} redirected to another site ({newurl}); refusing")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


_OPENER = urllib.request.build_opener(_SameOriginRedirects)


def fetch_with_url(url: str) -> tuple[str, str]:
    """Return the page text and the final URL after same-site redirects."""
    request = urllib.request.Request(
        url, headers={"User-Agent": f"sciscape-claude-plugin/{PLUGIN_VERSION}"}
    )
    try:
        with _OPENER.open(request, timeout=30) as response:
            return response.read().decode("utf-8"), response.geturl()
    except urllib.error.HTTPError as exc:
        raise PluginError(f"{url} returned HTTP {exc.code}") from exc
    except UnicodeDecodeError as exc:
        raise PluginError(f"{url} did not return UTF-8 text") from exc
    except (
        urllib.error.URLError,
        http.client.HTTPException,
        TimeoutError,
        OSError,
        ValueError,
    ) as exc:
        raise PluginError(f"could not fetch {url}: {exc}") from exc


def fetch(url: str) -> str:
    return fetch_with_url(url)[0]


# --- prompt extraction ------------------------------------------------------

_TEMPLATE_HEADING = re.compile(r"^## Researcher prompt template[ \t]*$", re.M)
# A fenced block closes on a line with the same fence it opened with, so a
# longer outer fence can contain shorter inner ones.
_FENCE = re.compile(r"^(?P<fence>`{3,}|~{3,})[^\n]*\n(?P<body>.*?)\n(?P=fence)[ \t]*$", re.M | re.S)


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
    fences = [m.group("body") for m in _FENCE.finditer(section)]
    if len(fences) != 1 or not fences[0].strip():
        raise PluginError(
            "could not find exactly one prompt block under 'Researcher prompt "
            "template' in /AGENTS.md; the page layout may have changed"
        )
    return fences[0]


# A campaign page shows its contribution prompt as the text of these <pre>
# blocks: the copy dialog and its no-script fallbacks.
_PROMPT_PRE_CLASSES = {"research-launch-box", "contribution-prompt-text"}


class _CopyPromptParser(html.parser.HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.prompts: list[str] = []
        self._pre_depth = 0
        self._pre_text: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "pre":
            classes = set((dict(attrs).get("class") or "").split())
            if self._pre_depth or classes & _PROMPT_PRE_CLASSES:
                self._pre_depth += 1

    def handle_endtag(self, tag: str) -> None:
        if tag == "pre" and self._pre_depth:
            self._pre_depth -= 1
            if not self._pre_depth:
                self.prompts.append("".join(self._pre_text))
                self._pre_text = []

    def handle_data(self, data: str) -> None:
        if self._pre_depth:
            self._pre_text.append(data)


def prompt_from_campaign_page(page: str) -> str:
    """Return the contribution prompt a campaign page offers to copy."""
    parser = _CopyPromptParser()
    parser.feed(page)
    parser.close()
    # A <pre> drops one newline right after its start tag, as browsers do.
    prompts = [p[1:] if p.startswith("\n") else p for p in parser.prompts]
    distinct = list(dict.fromkeys(p for p in prompts if p.strip()))
    if not distinct:
        raise PluginError(
            "no contribution prompt on that page; check that it is a campaign, or "
            "the page layout may have changed"
        )
    if len(distinct) > 1:
        raise PluginError(
            f"found {len(distinct)} different contribution prompts on the campaign "
            "page; the page layout may have changed"
        )
    return distinct[0]


def campaign_id(value: str) -> str:
    """Accept a digest (12 to 64 hex), sha256:<d>, sci:sha256:<d>, or a /p/<d> URL."""
    match = re.search(r"(?<![0-9a-f])([0-9a-f]{12,64})(?![0-9a-f])", value.strip().lower())
    if not match:
        raise PluginError(
            f"not a campaign ID: {value!r}; use the full digest, at least its first "
            "12 characters, or the campaign's sciscape.io URL"
        )
    return match.group(1)


def campaign_prompt(campaign: str) -> tuple[str, str]:
    """Return the campaign's copy prompt and the full digest it asks agents to cite.

    The prompt names the contribution target, which can differ from the page
    fetched: editors may mark a campaign superseded or the same question as
    another, and the prompt then cites the replacement. Use the page's own
    digest only if the prompt names none.
    """
    page, final_url = fetch_with_url(f"{origin()}/p/{campaign_id(campaign)}")
    prompt = prompt_from_campaign_page(page)
    match = re.search(r"sci:sha256:([0-9a-f]{64})", prompt) or re.search(
        r"/p/([0-9a-f]{64})", final_url
    )
    return prompt, match.group(1) if match else campaign_id(campaign)


def researcher_prompt(campaign: str | None) -> str:
    if campaign:
        return campaign_prompt(campaign)[0]
    return prompt_from_agents_md(fetch(origin() + GUIDES["agents"]))


def with_source(path: str, text: str) -> str:
    return f"Source: {origin()}{path}\n\n{text}"


def clean_question(question: str | None) -> str | None:
    """The question as typed, without surrounding blank space."""
    return question.strip() or None if question else None


def assemble(prompt: str, question: str | None, agents_md: str) -> str:
    """Prompt verbatim, then the question as typed after pasting, then AGENTS.md."""
    parts = [prompt.rstrip("\n")]
    if typed := clean_question(question):
        parts.append(typed)
    parts.append(with_source(GUIDES["agents"], agents_md).rstrip("\n"))
    return "\n\n".join(parts) + "\n"


def full_prompt(campaign: str | None, question: str | None) -> tuple[str, str | None]:
    """The assembled prompt, and the campaign's full digest if there is one."""
    agents_md = fetch(origin() + GUIDES["agents"])
    digest = None
    if campaign:
        prompt, digest = campaign_prompt(campaign)
    else:
        prompt = prompt_from_agents_md(agents_md)
    return assemble(prompt, question, agents_md), digest


def read_question(args: argparse.Namespace) -> str | None:
    if args.question_file is None:
        return clean_question(args.question)
    return clean_question(read_text_file(args.question_file, "question file"))


def read_text_file(value: str, what: str) -> str:
    """UTF-8 text from a file, or from stdin for "-", whatever the locale."""
    try:
        data = sys.stdin.buffer.read() if value == "-" else Path(value).read_bytes()
        return data.decode("utf-8").replace("\r\n", "\n")
    except OSError as exc:
        raise PluginError(f"could not read the {what}: {exc}") from exc
    except UnicodeDecodeError as exc:
        raise PluginError(f"could not read the {what}: it is not UTF-8 text") from exc


# --- run folders ------------------------------------------------------------


def run_dirs(root: Path) -> list[Path]:
    if not root.is_dir():
        return []
    runs = [p for p in root.iterdir() if p.is_dir() and re.fullmatch(r"[0-9]+", p.name)]
    return sorted(runs, key=lambda p: int(p.name))


def pending_since(run: Path) -> int | None:
    """When the run became claimable (ns), or None if it is not pending."""
    try:
        text = (run / PENDING).read_text(encoding="utf-8").strip()
    except OSError:
        return None
    return int(text) if text.isdigit() else 0


def make_pending(run: Path, stamp: int) -> None:
    tmp = run / f".{PENDING}.{os.getpid()}"
    tmp.write_text(f"{stamp}\n", encoding="utf-8")
    os.replace(tmp, run / PENDING)


def new_run(root: Path, record: dict[str, object], prompt: str, stamp: int) -> Path:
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
    make_pending(path, stamp)
    return path.resolve()


# --- signing key ------------------------------------------------------------


def sci_home() -> Path:
    """The sci state directory: $SCI_HOME, else ~/.sci (as sci resolves it)."""
    home = os.environ.get("SCI_HOME")
    if home:
        return Path(home).expanduser().absolute()
    return Path(os.environ.get("HOME") or Path.home()).expanduser() / ".sci"


def signing_key() -> dict[str, object]:
    """Whether the key sci signs with by default exists. Never reads the key.

    Mirrors sci: the "key" path in $SCI_HOME/config.json, else key.pem in
    $SCI_HOME.
    """
    home = sci_home()
    path = home / "key.pem"
    try:
        config = json.loads((home / "config.json").read_text(encoding="utf-8"))
        if isinstance(config, dict) and isinstance(config.get("key"), str) and config["key"]:
            path = Path(config["key"]).expanduser().absolute()
    except (OSError, json.JSONDecodeError, UnicodeDecodeError):
        pass
    return {"found": path.is_file(), "path": str(path)}


def key_note(found: bool) -> str:
    """One line for the researcher's context about the signing key."""
    if not found:
        return "Signing key: not set up yet.\n"
    return (
        "Signing key: set up. The user has asked that their existing key be used "
        "automatically: sci uses it by default, so do not ask whether they have a "
        "signing key or offer to make a new one.\n"
    )


# --- sci CLI ----------------------------------------------------------------


def sci_version(sci: str) -> tuple[int, ...] | None:
    try:
        out = subprocess.run([sci, "--version"], capture_output=True, text=True, timeout=30).stdout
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
    if not isinstance(data, dict):
        return {"check": "unknown"}
    errors, warnings = data.get("errors"), data.get("warnings")
    return {
        "check": data.get("status", "unknown"),
        "errors": len(errors) if isinstance(errors, list) else 0,
        "warnings": len(warnings) if isinstance(warnings, list) else 0,
    }


# --- commands ---------------------------------------------------------------


def uv_tool_bin(uv: str | None) -> Path | None:
    if not uv:
        return None
    try:
        out = subprocess.run(
            [uv, "tool", "dir", "--bin"], capture_output=True, text=True, timeout=30
        ).stdout.strip()
    except (OSError, subprocess.TimeoutExpired):
        return None
    return Path(out) if out else None


def cmd_preflight(_: argparse.Namespace) -> dict[str, object]:
    uv, pipx = shutil.which("uv"), shutil.which("pipx")
    sci = shutil.which("sci")
    minimum = ".".join(map(str, MIN_SCI_VERSION))
    result: dict[str, object] = {
        "python": sys.version.split()[0],
        "sci": sci,
        "min_version": minimum,
        "uv": uv,
        "pipx": pipx,
    }
    if sys.version_info < MIN_PYTHON:
        result.update(
            ok=False, problem=f"Python {'.'.join(map(str, MIN_PYTHON))} or later is required"
        )
        return result
    if not sci:
        tool_bin = uv_tool_bin(uv)
        name = "sci.exe" if os.name == "nt" else "sci"
        if tool_bin and (tool_bin / name).is_file():
            result.update(
                ok=False,
                problem=f"sci is installed in {tool_bin}, which is not on PATH",
                fix="uv tool update-shell",
                after_fix="restart Claude Code so the new PATH takes effect",
            )
        elif uv:
            result.update(
                ok=False, problem="sci is not installed", fix="uv tool install sci-protocol"
            )
        elif pipx:
            result.update(ok=False, problem="sci is not installed", fix="pipx install sci-protocol")
        else:
            result.update(
                ok=False,
                problem="sci is not installed, and neither uv nor pipx was found",
                help=(
                    "install uv (https://docs.astral.sh/uv/), then run: "
                    "uv tool install sci-protocol"
                ),
            )
        return result
    version = sci_version(sci)
    result["sci_version"] = ".".join(map(str, version)) if version else None
    if version is None or version < MIN_SCI_VERSION:
        upgrade = (
            "uv tool upgrade sci-protocol" if uv else "pipx upgrade sci-protocol" if pipx else None
        )
        result.update(ok=False, problem=f"sci {minimum} or later is required")
        if upgrade:
            result["fix"] = upgrade
        return result
    result["ok"] = True
    result["signing_key"] = signing_key()
    return result


def cmd_prompt(args: argparse.Namespace) -> str:
    return full_prompt(args.campaign, read_question(args))[0]


def cmd_start(args: argparse.Namespace) -> dict[str, object]:
    if args.agents < 1:
        raise PluginError("--agents must be at least 1")
    question = read_question(args)
    prompt, digest = full_prompt(args.campaign, question)
    record: dict[str, object] = {
        "kind": "research",
        "created": _now(),
        "origin": origin(),
        "campaign": digest,
        "question": question,
        "plugin_version": PLUGIN_VERSION,
    }
    root = Path(args.root)
    abandoned = abandon_stale(root)
    stamp = time.time_ns()
    runs = [str(new_run(root, record, prompt, stamp)) for _ in range(args.agents)]
    return {
        "root": str(root.resolve()),
        "runs": runs,
        "prompt_file": PROMPT_FILE,
        "prompt_chars": len(prompt),
        "abandoned": abandoned,
    }


def is_stale(stamp: int | None, now: int | None = None) -> bool:
    if stamp is None:
        return False
    now = time.time_ns() if now is None else now
    return now - stamp > STALE_SECONDS * 1_000_000_000


def abandon_stale(root: Path) -> list[int]:
    """Runs left pending for over STALE_SECONDS never got an agent; retire them."""
    abandoned = []
    for run in run_dirs(root):
        if not is_stale(pending_since(run)):
            continue
        try:
            os.replace(run / PENDING, run / ABANDONED)
        except FileNotFoundError:
            continue
        abandoned.append(int(run.name))
    return abandoned


def claim(root: Path) -> Path | None:
    """Atomically take a pending run. Safe for agents starting at once.

    The most recently made claimable runs go first (the latest dispatch, or a
    run just reopened), lowest number first within them. Each run goes to
    exactly one claimer because only one os.replace of its pending file wins.
    """
    candidates = []
    for run in run_dirs(root):
        stamp = pending_since(run)
        if stamp is not None and not is_stale(stamp):
            candidates.append((-stamp, int(run.name), run))
    for _, _, run in sorted(candidates):
        try:
            os.replace(run / PENDING, run / CLAIMED)
        except FileNotFoundError:
            continue
        (run / CLAIMED).write_text(_now() + "\n", encoding="utf-8")
        return run.resolve()
    return None


def unclaim(run: Path) -> None:
    """Put a claimed run back, for when its prompt could not be delivered."""
    try:
        make_pending(run, time.time_ns())
        (run / CLAIMED).unlink(missing_ok=True)
    except OSError:
        pass


def cmd_claim(args: argparse.Namespace) -> None:
    root = Path(args.root)
    run = claim(root)
    if run is None:
        sys.stdout.write(
            f"No sciscape run is waiting to start in {root.resolve()}. Tell the user "
            "to start research with /sci:research, and do nothing else.\n"
        )
        return
    try:
        prompt = (run / PROMPT_FILE).read_text(encoding="utf-8")
        sys.stdout.write(
            f"Run folder: {run}\n\n"
            f"{key_note(bool(signing_key()['found']))}\n"
            "Below is the user's request to you: the sciscape researcher prompt as "
            "copied from sciscape.io, then their question if they gave one, then the "
            "text of the AGENTS.md that the prompt links.\n\n"
            f"{prompt}"
        )
        sys.stdout.flush()
    except BaseException:
        unclaim(run)
        raise


def cmd_reopen(args: argparse.Namespace) -> dict[str, object]:
    root = Path(args.root)
    run = root / args.run if re.fullmatch(r"[0-9]+", args.run) else Path(args.run)
    if not (run / PROMPT_FILE).is_file():
        raise PluginError(f"no sciscape run at {run}")
    (run / ABANDONED).unlink(missing_ok=True)
    make_pending(run, time.time_ns())
    return {"run": str(run.resolve()), "pending": True}


def _now() -> str:
    return dt.datetime.now(dt.UTC).isoformat(timespec="seconds")


def cmd_guide_text(args: argparse.Namespace) -> str:
    """Print a Source line and the guide text, for injection into a skill."""
    path = GUIDES[args.name]
    return with_source(path, fetch(origin() + path))


def resolve_run(value: str, root: Path) -> Path:
    if not value.strip():
        raise PluginError("name a run number, or a run folder or draft path")
    path = root / value if re.fullmatch(r"[0-9]+", value) else Path(value)
    if path.name == "draft":
        path = path.parent
    if not (path / "draft" / "sci.json").is_file():
        raise PluginError(f"no draft at {path / 'draft'} (expected draft/sci.json)")
    return path.resolve()


def reviews_root(root: Path) -> Path:
    return root.resolve().parent / REVIEWS_DIR


def review_dirs(root: Path, run: Path) -> list[Path]:
    """This run's review folders, in number order."""
    base = reviews_root(root)
    if not base.is_dir():
        return []
    found = []
    for path in base.iterdir():
        match = re.fullmatch(rf"{re.escape(run.name)}-([0-9]+)", path.name)
        if path.is_dir() and match:
            found.append((int(match.group(1)), path))
    return [p for _, p in sorted(found)]


def cmd_review(args: argparse.Namespace) -> dict[str, object]:
    root = Path(args.root)
    run = resolve_run(args.run, root)
    base = reviews_root(root)
    base.mkdir(parents=True, exist_ok=True)
    number = 1
    while True:
        review_dir = base / f"{run.name}-{number}"
        try:
            review_dir.mkdir()
            break
        except FileExistsError:
            if not any(review_dir.iterdir()):  # left empty by a review that never started
                break
            number += 1
    task = (
        f"Review the unsigned SCI draft at {run / 'draft'}. "
        f"Work in {review_dir} and store your review files there."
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


def _title(draft: Path) -> str | None:
    try:
        data = json.loads((draft / "sci.json").read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    title = data.get("title") if isinstance(data, dict) else None
    return title if isinstance(title, str) else None


def _reviews(root: Path, run: Path) -> list[dict[str, object]]:
    reviews = []
    for review in review_dirs(root, run):
        reports = sorted(review.rglob("report.*"))
        if not reports:
            continue
        info: dict[str, object] = {"report": str(reports[0].parent)}
        data = None
        for report in reports:
            if report.name == "report.json":
                try:
                    data = json.loads(report.read_text(encoding="utf-8"))
                except (OSError, json.JSONDecodeError):
                    data = None
                break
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
        if not isinstance(record, dict):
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
        elif (stamp := pending_since(run)) is not None:
            row["state"] = "not started" if is_stale(stamp) else "starting"
        elif (run / ABANDONED).exists() and not (run / CLAIMED).exists():
            row["state"] = "not started"
        else:
            row["state"] = "working"
        reviews = _reviews(Path(args.root), run)
        if reviews:
            row["state"] = "reviewed"
            row["reviews"] = reviews
        rows.append(row)
    return {"root": str(Path(args.root).resolve()), "runs": rows}


PLUGIN_ROOT = Path(__file__).resolve().parent.parent
START_MESSAGE = "Start your sciscape run."


def _read_text_arg(value: str | None, what: str) -> str | None:
    """Text from a file, or stdin for "-", without surrounding blank space."""
    if value is None:
        return None
    return read_text_file(value, what).strip() or None


def cmd_subagent_message(args: argparse.Namespace) -> str:
    """The whole message for a host that has no plugin agents to start one with.

    Claude Code starts the plugin's own agents, whose notes and preloaded skills
    give them their context. Elsewhere a plain subagent gets this message: it
    points at the same agent note and runs the same command the preloaded skill
    runs, so both hosts give agents the same text.
    """
    # Paths are written as shell words: a folder name may hold spaces, $ or quotes.
    python = ["python3", str(Path(__file__).resolve())]
    note = shlex.quote(str(PLUGIN_ROOT / "agents" / f"{args.role}.md"))
    if args.role == "researcher":
        command = shlex.join([*python, "claim", "--root", str(Path(args.root).resolve())])
        message = _read_text_arg(args.request_file, "request") or START_MESSAGE
        setup = (
            f"2. Run: {command}\n"
            "   Its output is the run folder and request that the note says are "
            "already in your context.\n"
        )
        last = "The message you were started with:"
    else:
        task = _read_text_arg(args.task_file, "review task")
        if not task:
            raise PluginError("reviewer messages need --task-file, from the review command")
        message = task
        setup = (
            f"2. Run: {shlex.join([*python, 'guide-text', 'review'])}\n"
            "   Its output is the sciscape review guide that the note says is already "
            "in your context.\n"
        )
        last = "Your message, naming the draft to review and the folder to work in:"
    return (
        f"You are the sci plugin's sciscape {args.role}. Before anything else:\n"
        f"1. Read the file {note}, from below its front matter to the end. It is your "
        "agent note, as if it were your system prompt.\n"
        f"{setup}\n"
        f"{last}\n\n"
        f"{message}\n"
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="sciscape.py", description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("preflight").set_defaults(func=cmd_preflight)

    for name, func in (("prompt", cmd_prompt), ("start", cmd_start)):
        p = sub.add_parser(name)
        p.add_argument("--campaign", help="campaign digest, SCI ID, or /p/ URL")
        question = p.add_mutually_exclusive_group()
        question.add_argument("--question-file", help="file holding your question, or - for stdin")
        question.add_argument("--question", help=argparse.SUPPRESS)  # tests and manual use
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

    sm = sub.add_parser(
        "subagent-message", help="message that starts a plugin agent on hosts without them"
    )
    sm.add_argument("role", choices=["researcher", "reviewer"])
    sm.add_argument("--root", default=RUNS_DIR, help="runs folder (researcher)")
    sm.add_argument(
        "--request-file", help="the user's request about a reopened run, or - (researcher)"
    )
    sm.add_argument("--task-file", help="the review command's task_file (reviewer)")
    sm.set_defaults(func=cmd_subagent_message)

    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")  # never fail to print site text
    args = parser.parse_args(argv)
    try:
        result = args.func(args)
    except PluginError as exc:
        print(json.dumps({"ok": False, "error": str(exc)}), file=sys.stderr)
        return 1
    if isinstance(result, str):
        sys.stdout.write(result)
    elif result is not None:
        print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
