"""Offline tests. A local HTTP server stands in for sciscape.io."""

from __future__ import annotations

import contextlib
import http.server
import json
import os
import re
import shlex
import stat
import subprocess
import sys
import textwrap
import threading
import time
from collections.abc import Generator, Iterator
from pathlib import Path
from typing import Any

import pytest

REPO = Path(__file__).resolve().parents[1]
PLUGIN = REPO / "plugins" / "sci"
FIXTURES = REPO / "tests" / "fixtures"
SCRIPT = PLUGIN / "scripts" / "sciscape.py"
CAMPAIGN = "eea431f0a6a19dfae4ce3c15b8d50170c617e596c8ddf97c25bbafcd0631c0aa"
# A campaign that editors marked superseded by CAMPAIGN: its page offers
# CAMPAIGN's contribution prompt.
SUPERSEDED = "0123456789ab" + "c" * 52
TIMEOUT = 60
UNUSED = "http://unused"

sys.path.insert(0, str(PLUGIN / "scripts"))
import sciscape  # noqa: E402

AGENTS_MD = (FIXTURES / "AGENTS.md").read_text(encoding="utf-8")
# Extracted independently of the code under test (see test_fixtures_agree).
_PROMPT_MATCH = re.search(
    r"## Researcher prompt template\n\n.*?\n\n```text\n(.*?)\n```", AGENTS_MD, re.S
)
assert _PROMPT_MATCH is not None, "the AGENTS.md fixture has no prompt block"
EXPECTED_PROMPT = _PROMPT_MATCH.group(1)
CAMPAIGN_PROMPT = (FIXTURES / "campaign_prompt.txt").read_text(encoding="utf-8")


def _body(name: str) -> bytes:
    return (FIXTURES / name).read_bytes()


# --- fake site and helpers ----------------------------------------------------


class _Handler(http.server.BaseHTTPRequestHandler):
    other_origin = ""  # set per server: a second site for cross-host redirects

    def do_GET(self) -> None:
        routes = {
            "/AGENTS.md": lambda: self._ok(_body("AGENTS.md")),
            f"/p/{CAMPAIGN}": lambda: self._ok(_body("campaign.html")),
            f"/p/{CAMPAIGN[:12]}": lambda: self._redirect(f"/p/{CAMPAIGN}"),
            f"/p/{SUPERSEDED}": lambda: self._ok(_body("campaign.html")),
            "/md/REVIEW.md": lambda: self._ok(_body("REVIEW.md")),
            "/md/REVIEWER.md": lambda: self._ok(_body("REVIEWER.md")),
            "/md/VOTING.md": lambda: self._ok(_body("VOTING.md")),
            "/md/TASTE.md": lambda: self._ok(_body("TASTE.md")),
            "/md/LANDSCAPE.md": lambda: self._ok(_body("LANDSCAPE.md")),
            "/md/CAMPAIGNS.md": lambda: self._ok(b"# Campaigns and shared workflows\n\nFixture.\n"),
            "/md/PUBLISHING.md": lambda: self._redirect(f"{self.other_origin}/md/PUBLISHING.md"),
            "/short": lambda: self._short(),
            "/latin1": lambda: self._ok("caf\xe9\n".encode("latin-1")),
        }
        handler = routes.get(self.path)
        if handler is None:
            self.send_error(404)
        else:
            handler()

    def _ok(self, body: bytes) -> None:
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _redirect(self, location: str) -> None:
        self.send_response(302)
        self.send_header("Location", location)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def _short(self) -> None:
        self.send_response(200)
        self.send_header("Content-Length", "1000")
        self.end_headers()
        self.wfile.write(b"too short")

    def log_message(self, format: str, *args: object) -> None:
        pass


@contextlib.contextmanager
def fake_site() -> Generator[str]:
    class handler(_Handler):  # a fresh class, so other_origin is per site
        pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    other = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    handler.other_origin = f"http://127.0.0.1:{other.server_address[1]}"
    for srv in (server, other):
        threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}"
    finally:
        for srv in (server, other):
            srv.shutdown()
            srv.server_close()


@pytest.fixture
def origin() -> Iterator[str]:
    """The origin of a fake sciscape.io that serves the test fixtures."""
    with fake_site() as url:
        yield url


@pytest.fixture
def runs(tmp_path: Path) -> Path:
    """The default runs folder, inside the test's working folder (tmp_path)."""
    return tmp_path / "sci-runs"


def run(
    origin: str,
    cwd: Path | str,
    *args: str,
    stdin: str | None = None,
    env: dict[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    full_env = {
        **os.environ,
        "SCISCAPE_ORIGIN": origin,
        "NO_PROXY": "127.0.0.1",
        "no_proxy": "127.0.0.1",
        **(env or {}),
    }
    return subprocess.run(
        [sys.executable, str(SCRIPT), *args],
        cwd=cwd,
        env=full_env,
        input=stdin,
        capture_output=True,
        text=True,
        timeout=TIMEOUT,
    )


def status(cwd: Path) -> dict[int, dict[str, Any]]:
    proc = run(UNUSED, cwd, "status", "--no-check")
    return {row["run"]: row for row in json.loads(proc.stdout)["runs"]}


def claim(cwd: Path, env: dict[str, str] | None = None) -> str:
    return run(UNUSED, cwd, "claim", env=env).stdout


def expected(origin: str, prompt: str, question: str | None) -> str:
    """The assembled prompt the script should write for this fake origin."""
    return sciscape.assemble(prompt, question, AGENTS_MD).replace(
        f"Source: {sciscape.DEFAULT_ORIGIN}/", f"Source: {origin}/", 1
    )


def fake_sci(folder: Path, script: str) -> Path:
    """Write an executable `sci` that runs the given shell script."""
    folder.mkdir(exist_ok=True)
    fake = folder / "sci"
    fake.write_text(f"#!/bin/sh\n{script}\n")
    fake.chmod(fake.stat().st_mode | stat.S_IEXEC)
    return fake


# --- signing key --------------------------------------------------------------
# The plugin reports whether sci's default key exists, without reading it.


@pytest.fixture
def sci_home(tmp_path: Path) -> Path:
    home = tmp_path / "sci-home"
    home.mkdir()
    return home


def claim_text(tmp_path: Path, origin: str, sci_home: Path) -> str:
    run(origin, tmp_path, "start")
    return claim(tmp_path, env={"SCI_HOME": str(sci_home)})


def test_default_key(sci_home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SCI_HOME", str(sci_home))  # run in-process for the path rules
    key = sci_home / "key.pem"
    assert sciscape.signing_key() == {"found": False, "path": str(key)}
    key.write_text("unreadable by design\n")
    key.chmod(0)  # existence alone counts; never opened
    try:
        assert sciscape.signing_key()["found"]
    finally:
        key.chmod(0o600)


def test_configured_key_path(
    tmp_path: Path, sci_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    custom = tmp_path / "elsewhere" / "lab.pem"
    custom.parent.mkdir()
    custom.write_text("x\n")
    (sci_home / "key.pem").write_text("x\n")
    (sci_home / "config.json").write_text(json.dumps({"key": str(custom)}))
    monkeypatch.setenv("SCI_HOME", str(sci_home))
    assert sciscape.signing_key() == {"found": True, "path": str(custom)}
    custom.unlink()  # the configured key wins even when it is missing
    assert not sciscape.signing_key()["found"]


def test_agent_is_told_to_use_an_existing_key(tmp_path: Path, origin: str, sci_home: Path) -> None:
    (sci_home / "key.pem").write_text("x\n")
    text = claim_text(tmp_path, origin, sci_home)
    assert "\n\nSigning key: set up." in text
    assert "do not ask whether they have a signing key" in text
    assert str(sci_home) not in text  # the agent needs no path


def test_agent_is_told_when_there_is_no_key(tmp_path: Path, origin: str, sci_home: Path) -> None:
    text = claim_text(tmp_path, origin, sci_home)
    assert "\n\nSigning key: not set up yet.\n\nBelow" in text


# --- prompt extraction --------------------------------------------------------


def test_fixtures_agree() -> None:
    assert EXPECTED_PROMPT.startswith("You are a researcher using SCI.")
    assert CAMPAIGN_PROMPT.startswith("You are a researcher using SCI.")
    assert f"sci:sha256:{CAMPAIGN}" in CAMPAIGN_PROMPT


def test_plain_prompt_is_the_template_block() -> None:
    assert sciscape.prompt_from_agents_md(AGENTS_MD) == EXPECTED_PROMPT


def test_missing_template_fails() -> None:
    with pytest.raises(sciscape.PluginError):
        sciscape.prompt_from_agents_md("# AGENTS\n\nNo template here.\n")


def test_two_templates_fail() -> None:
    section = AGENTS_MD[AGENTS_MD.index("## Researcher prompt template") :]
    with pytest.raises(sciscape.PluginError):
        sciscape.prompt_from_agents_md(AGENTS_MD + "\n" + section)


def test_longer_fence_keeps_inner_code_blocks() -> None:
    body = "Line one.\n\n```sh\nsci check draft\n```\n\nLast line."
    page = f"## Researcher prompt template\n\nPaste this.\n\n````text\n{body}\n````\n\n## Next\n"
    assert sciscape.prompt_from_agents_md(page) == body


def test_two_blocks_in_the_section_fail() -> None:
    page = "## Researcher prompt template\n\n```text\na\n```\n\n```text\nb\n```\n"
    with pytest.raises(sciscape.PluginError):
        sciscape.prompt_from_agents_md(page)


def test_campaign_prompt_is_the_whole_unescaped_pre_text() -> None:
    page = (FIXTURES / "campaign.html").read_text(encoding="utf-8")
    assert sciscape.prompt_from_campaign_page(page) == CAMPAIGN_PROMPT


def test_pre_newline_after_start_tag_is_dropped() -> None:
    page = '<pre class="research-launch-box">\nYou are a researcher.</pre>'
    assert sciscape.prompt_from_campaign_page(page) == "You are a researcher."


@pytest.mark.parametrize(
    "page", ["<button data-copy-prompt='x'>Copy</button>", '<pre class="code">x</pre>']
)
def test_page_without_prompt_fails(page: str) -> None:
    with pytest.raises(sciscape.PluginError):
        sciscape.prompt_from_campaign_page(page)


def test_conflicting_prompts_fail() -> None:
    page = '<pre class="research-launch-box">a</pre><pre class="contribution-prompt-text">b</pre>'
    with pytest.raises(sciscape.PluginError):
        sciscape.prompt_from_campaign_page(page)


@pytest.mark.parametrize(
    "value",
    [
        CAMPAIGN,
        CAMPAIGN[:12],
        f"sha256:{CAMPAIGN}",
        f"sci:sha256:{CAMPAIGN}",
        f"https://sciscape.io/p/{CAMPAIGN}#cited-by",
        CAMPAIGN.upper(),
    ],
)
def test_campaign_id_forms(value: str) -> None:
    assert CAMPAIGN.startswith(sciscape.campaign_id(value))


@pytest.mark.parametrize("bad", ["not a digest", CAMPAIGN[:11]])
def test_bad_campaign_ids_fail(bad: str) -> None:
    with pytest.raises(sciscape.PluginError):
        sciscape.campaign_id(bad)


# --- assembly -----------------------------------------------------------------


def test_order_and_exactness() -> None:
    text = sciscape.assemble(EXPECTED_PROMPT, "  Does X hold?\n", "# Guide\n")
    assert text.startswith(EXPECTED_PROMPT + "\n\nDoes X hold?\n\nSource: ")
    assert text.endswith("/AGENTS.md\n\n# Guide\n")


@pytest.mark.parametrize("question", [None, "", "  \n"])
def test_no_question(question: str | None) -> None:
    text = sciscape.assemble(EXPECTED_PROMPT, question, "# Guide\n")
    assert text.startswith(EXPECTED_PROMPT + "\n\nSource: ")


# --- fetching -----------------------------------------------------------------


def test_same_site_redirect_is_followed(tmp_path: Path, runs: Path, origin: str) -> None:
    proc = run(origin, tmp_path, "start", "--campaign", CAMPAIGN[:12])
    assert proc.returncode == 0, proc.stderr
    record = json.loads((runs / "1" / "run.json").read_text())
    assert record["campaign"] == CAMPAIGN  # full digest, not the prefix


def test_campaign_records_the_id_the_prompt_cites(tmp_path: Path, runs: Path, origin: str) -> None:
    proc = run(origin, tmp_path, "start", "--campaign", SUPERSEDED)
    assert proc.returncode == 0, proc.stderr
    record = json.loads((runs / "1" / "run.json").read_text())
    assert record["campaign"] == CAMPAIGN  # the replacement, not the page fetched


def test_cross_site_redirect_is_refused(tmp_path: Path, origin: str) -> None:
    proc = run(origin, tmp_path, "guide-text", "publishing")
    assert proc.returncode == 1
    assert proc.stdout == ""
    assert "redirected to another site" in proc.stderr


@pytest.mark.parametrize("route", ["/short", "/latin1"])
def test_bad_bodies_are_clean_errors(origin: str, route: str) -> None:
    scripts, url = str(PLUGIN / "scripts"), origin + route
    code = (
        f"import sys; sys.path.insert(0, {scripts!r}); import sciscape\n"
        f"try:\n    sciscape.fetch({url!r})\n"
        "except sciscape.PluginError as e:\n    print('PluginError', e)\n"
    )
    proc = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        timeout=TIMEOUT,
        env={**os.environ, "NO_PROXY": "127.0.0.1", "no_proxy": "127.0.0.1"},
    )
    assert "PluginError" in proc.stdout, route + proc.stderr
    assert "Traceback" not in proc.stderr


def test_fetch_failure_is_an_error_not_a_fallback(tmp_path: Path, runs: Path, origin: str) -> None:
    proc = run(origin, tmp_path, "start", "--campaign", "0" * 64)
    assert proc.returncode == 1
    assert "HTTP 404" in proc.stderr
    assert not runs.exists()


# --- starting runs ------------------------------------------------------------


def test_start_writes_identical_prompts(tmp_path: Path, runs: Path, origin: str) -> None:
    question = 'Does X hold? It\'s "quoted" -v $HOME `x`'
    proc = run(
        origin, tmp_path, "start", "--agents", "3", "--question-file", "-", stdin=question + "\n"
    )
    assert proc.returncode == 0, proc.stderr
    out = json.loads(proc.stdout)
    assert out["root"] == str(runs.resolve())
    paths = [Path(p) for p in out["runs"]]
    assert [p.name for p in paths] == ["1", "2", "3"]
    prompts = {(p / "prompt.txt").read_text(encoding="utf-8") for p in paths}
    assert len(prompts) == 1
    assert prompts.pop() == expected(origin, EXPECTED_PROMPT, question)
    assert json.loads((paths[0] / "run.json").read_text())["question"] == question


def test_question_file_path(tmp_path: Path, runs: Path, origin: str) -> None:
    qfile = tmp_path / "q.txt"
    qfile.write_text("Is café → 日本 fine?\n", encoding="utf-8")
    proc = run(origin, tmp_path, "start", "--question-file", str(qfile))
    assert proc.returncode == 0, proc.stderr
    assert "Is café → 日本 fine?" in (runs / "1" / "prompt.txt").read_text(encoding="utf-8")


def test_campaign_run_has_campaign_prompt_and_agents_md(
    tmp_path: Path, runs: Path, origin: str
) -> None:
    proc = run(
        origin,
        tmp_path,
        "start",
        "--campaign",
        f"sci:sha256:{CAMPAIGN}",
        "--question",
        "Which subquestion?",
    )
    assert proc.returncode == 0, proc.stderr
    prompt = (runs / "1" / "prompt.txt").read_text(encoding="utf-8")
    assert prompt == expected(origin, CAMPAIGN_PROMPT, "Which subquestion?")
    assert prompt.endswith(AGENTS_MD)
    assert json.loads((runs / "1" / "run.json").read_text())["campaign"] == CAMPAIGN


def test_start_numbers_continue(tmp_path: Path, origin: str) -> None:
    run(origin, tmp_path, "start")
    proc = run(origin, tmp_path, "start", "--agents", "2")
    assert [Path(p).name for p in json.loads(proc.stdout)["runs"]] == ["2", "3"]


def test_absolute_root_works_from_anywhere(tmp_path: Path, runs: Path, origin: str) -> None:
    elsewhere = tmp_path / "sub"
    elsewhere.mkdir()
    run(origin, elsewhere, "start", "--root", str(runs))
    assert (runs / "1" / "prompt.txt").is_file()
    assert claim(tmp_path).startswith(f"Run folder: {(runs / '1').resolve()}")


# --- claiming runs ------------------------------------------------------------


def test_each_claim_gets_its_own_run_and_exact_prompt(
    tmp_path: Path, runs: Path, origin: str
) -> None:
    run(origin, tmp_path, "start", "--agents", "2", "--question", "Does X hold?")
    texts = [claim(tmp_path), claim(tmp_path), claim(tmp_path)]
    for number, text in ((1, texts[0]), (2, texts[1])):
        prompt = (runs / str(number) / "prompt.txt").read_text(encoding="utf-8")
        assert text.startswith(f"Run folder: {(runs / str(number)).resolve()}\n\n")
        assert text.endswith("the prompt links.\n\n" + prompt)
    assert "No sciscape run is waiting" in texts[2]
    assert "/sci:research" in texts[2]


def test_parallel_claims_never_share_a_run(tmp_path: Path, runs: Path, origin: str) -> None:
    """Processes wait on a start file, then claim at the same moment."""
    run(origin, tmp_path, "start", "--agents", "8")
    go = tmp_path / "go"
    waiter = textwrap.dedent(f"""
        import os, sys, time
        sys.path.insert(0, {str(PLUGIN / "scripts")!r})
        import sciscape
        from pathlib import Path
        while not os.path.exists({str(go)!r}):
            time.sleep(0.001)
        run = sciscape.claim(Path({str(runs)!r}))
        print(run.name if run else "none")
    """)
    procs = [
        subprocess.Popen([sys.executable, "-c", waiter], stdout=subprocess.PIPE, text=True)
        for _ in range(12)
    ]
    time.sleep(1.0)  # let every process start and spin on the go file
    go.touch()
    results = [p.communicate(timeout=TIMEOUT)[0].strip() for p in procs]
    claimed = [r for r in results if r != "none"]
    assert sorted(claimed, key=int) == [str(n) for n in range(1, 9)]
    assert results.count("none") == 4


def test_latest_dispatch_is_claimed_first(tmp_path: Path, runs: Path, origin: str) -> None:
    run(origin, tmp_path, "start", "--question", "Old question")
    proc = run(origin, tmp_path, "start", "--question", "New question")
    assert json.loads(proc.stdout)["abandoned"] == []  # run 1 is not stale yet
    first = claim(tmp_path)
    assert first.startswith(f"Run folder: {(runs / '2').resolve()}")
    assert "New question" in first
    assert "Old question" in claim(tmp_path)  # the leftover is still claimable


def test_stale_runs_are_abandoned_and_skipped(tmp_path: Path, runs: Path, origin: str) -> None:
    run(origin, tmp_path, "start", "--question", "Old question")
    old = time.time_ns() - (sciscape.STALE_SECONDS + 5) * 1_000_000_000
    (runs / "1" / "pending").write_text(f"{old}\n")
    assert status(tmp_path)[1]["state"] == "not started"
    assert "No sciscape run is waiting" in claim(tmp_path)  # stale: never claimed
    proc = run(origin, tmp_path, "start", "--question", "New question")
    assert json.loads(proc.stdout)["abandoned"] == [1]
    assert not (runs / "1" / "pending").exists()
    assert (runs / "1" / "abandoned").exists()
    states = {n: row["state"] for n, row in status(tmp_path).items()}
    assert states == {1: "not started", 2: "starting"}


def test_reopen_targets_the_reopened_run(tmp_path: Path, runs: Path, origin: str) -> None:
    run(origin, tmp_path, "start", "--agents", "3")
    for _ in range(3):
        claim(tmp_path)
    run(UNUSED, tmp_path, "reopen", "2")
    run(UNUSED, tmp_path, "reopen", "1")
    assert claim(tmp_path).startswith(f"Run folder: {(runs / '1').resolve()}")
    assert claim(tmp_path).startswith(f"Run folder: {(runs / '2').resolve()}")


def test_reopen_an_abandoned_run(tmp_path: Path, runs: Path, origin: str) -> None:
    run(origin, tmp_path, "start")
    (runs / "1" / "pending").rename(runs / "1" / "abandoned")
    assert status(tmp_path)[1]["state"] == "not started"
    assert run(UNUSED, tmp_path, "reopen", "1").returncode == 0
    assert not (runs / "1" / "abandoned").exists()
    assert status(tmp_path)[1]["state"] == "starting"
    assert claim(tmp_path).startswith("Run folder: ")
    assert run(UNUSED, tmp_path, "reopen", "9").returncode == 1


def test_failed_delivery_puts_the_run_back(tmp_path: Path, runs: Path, origin: str) -> None:
    run(origin, tmp_path, "start", "--question", "x")
    proc = subprocess.Popen(  # the reader goes away before the prompt is written
        [sys.executable, str(SCRIPT), "claim"],
        cwd=tmp_path,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
    )
    assert proc.stdout is not None
    proc.stdout.close()
    proc.wait(timeout=TIMEOUT)
    assert proc.returncode != 0
    assert (runs / "1" / "pending").exists()
    assert not (runs / "1" / "claimed").exists()
    assert claim(tmp_path).startswith("Run folder: ")  # still claimable


def test_non_ascii_prompt_prints_whatever_the_locale(
    tmp_path: Path, runs: Path, origin: str
) -> None:
    run(origin, tmp_path, "start", "--question", "Is x → y? 日本")
    proc = subprocess.run(
        [sys.executable, str(SCRIPT), "claim"],
        cwd=tmp_path,
        capture_output=True,
        timeout=TIMEOUT,
        env={**os.environ, "PYTHONIOENCODING": "cp1252"},
    )
    assert proc.returncode == 0, proc.stderr
    assert "Is x → y? 日本" in proc.stdout.decode("utf-8")
    assert (runs / "1" / "claimed").exists()


def test_stray_folders_and_bad_files_do_not_crash(tmp_path: Path, runs: Path, origin: str) -> None:
    run(origin, tmp_path, "start")
    (runs / "²").mkdir()
    (runs / "notes").mkdir()
    (runs / "7").mkdir()
    (runs / "7" / "run.json").write_text("[]")
    for args in (("status", "--no-check"), ("claim",)):
        proc = run(UNUSED, tmp_path, *args)
        assert proc.returncode == 0, proc.stderr
    assert sorted(status(tmp_path)) == [1, 7]


# --- reviews and status -------------------------------------------------------


def make_draft(runs: Path, number: int = 1) -> Path:
    draft = runs / str(number) / "draft"
    draft.mkdir(parents=True)
    (draft / "sci.json").write_text('{"title": "A tested claim"}', encoding="utf-8")
    return draft


def test_reviews_get_their_own_folders_outside_the_run(
    tmp_path: Path, runs: Path, origin: str
) -> None:
    run(origin, tmp_path, "start")
    assert run(UNUSED, tmp_path, "review", "1").returncode == 1  # no draft yet
    assert run(UNUSED, tmp_path, "review", "").returncode == 1
    draft = make_draft(runs)
    first = json.loads(run(UNUSED, tmp_path, "review", "1").stdout)
    second = json.loads(run(UNUSED, tmp_path, "review", str(draft)).stdout)
    reviews = (tmp_path / "sci-reviews").resolve()
    assert Path(first["review_dir"]) == reviews / "1-1"
    assert Path(second["review_dir"]) == reviews / "1-2"
    assert first["task"] == (
        f"Review the unsigned SCI draft at {draft.resolve()}. "
        f"Work in {reviews / '1-1'} and store your review files there."
    )
    assert Path(first["task_file"]).read_text(encoding="utf-8") == first["task"] + "\n"
    assert not any(p.name.startswith("review") for p in (runs / "1").iterdir())


def test_an_empty_review_folder_is_reused(tmp_path: Path, runs: Path) -> None:
    make_draft(runs)
    (tmp_path / "sci-reviews" / "1-1").mkdir(parents=True)
    out = json.loads(run(UNUSED, tmp_path, "review", "1").stdout)
    assert out["review_dir"].endswith("1-1")


def test_status_states_and_review_verdicts(tmp_path: Path, runs: Path, origin: str) -> None:
    run(origin, tmp_path, "start", "--agents", "3")
    claim(tmp_path)
    claim(tmp_path)
    make_draft(runs, 1)
    make_draft(runs, 2)
    for number in (2, 10):
        folder = tmp_path / "sci-reviews" / f"2-{number}" / "review"
        folder.mkdir(parents=True)
        key = "verdict" if number == 2 else "disposition"
        (folder / "report.json").write_text(json.dumps({key: f"v{number}"}))
    rows = status(tmp_path)
    assert rows[1]["state"] == "draft"
    assert rows[1]["title"] == "A tested claim"
    assert rows[2]["state"] == "reviewed"
    assert [r["verdict"] for r in rows[2]["reviews"]] == ["v2", "v10"]  # numeric order
    assert rows[3]["state"] == "starting"


def test_status_check_results(tmp_path: Path, runs: Path) -> None:
    make_draft(runs)
    bin_dir = tmp_path / "bin"
    fake_sci(bin_dir, """echo '{"status": "error", "errors": [1, 2], "warnings": [3]}'""")
    path = f"{bin_dir}{os.pathsep}{os.environ.get('PATH', '')}"
    proc = run(UNUSED, tmp_path, "status", env={"PATH": path})
    row = json.loads(proc.stdout)["runs"][0]
    assert (row["check"], row["errors"], row["warnings"]) == ("error", 2, 1)
    proc = run(UNUSED, tmp_path, "status", env={"PATH": str(tmp_path / "empty")})
    assert json.loads(proc.stdout)["runs"][0]["check"] == "sci not installed"


# --- guides and preflight -----------------------------------------------------


@pytest.mark.parametrize(
    ("name", "fixture"),
    [
        ("voting", "VOTING.md"),
        ("review", "REVIEW.md"),
        ("reviewer", "REVIEWER.md"),
        ("taste", "TASTE.md"),
        ("landscape", "LANDSCAPE.md"),
    ],
)
def test_guide_text_is_source_line_plus_guide(
    tmp_path: Path, runs: Path, origin: str, name: str, fixture: str
) -> None:
    proc = run(origin, tmp_path, "guide-text", name)
    assert proc.returncode == 0, proc.stderr
    path = sciscape.GUIDES[name]
    assert proc.stdout == f"Source: {origin}{path}\n\n" + _body(fixture).decode()
    assert not runs.exists()


def test_guide_text_for_campaigns(tmp_path: Path, runs: Path, origin: str) -> None:
    proc = run(origin, tmp_path, "guide-text", "campaigns")
    assert proc.stdout.endswith("# Campaigns and shared workflows\n\nFixture.\n")
    assert not runs.exists()


def test_preflight_reports_missing_sci(tmp_path: Path) -> None:
    empty = tmp_path / "empty"
    empty.mkdir()
    proc = run(UNUSED, tmp_path, "preflight", env={"PATH": str(empty)})
    out = json.loads(proc.stdout)
    assert not out["ok"]
    assert "not installed" in out["problem"]
    assert "help" in out  # neither uv nor pipx: explain, no command


@pytest.mark.parametrize(("version", "ok"), [("0.4.0", True), ("0.3.9", False)])
def test_preflight_checks_the_sci_version(tmp_path: Path, version: str, ok: bool) -> None:
    bin_dir = tmp_path / "bin"
    fake_sci(bin_dir, f"echo 'sci {version} (pysci {version}, SCI protocol 0.1)'")
    out = json.loads(run(UNUSED, tmp_path, "preflight", env={"PATH": str(bin_dir)}).stdout)
    assert out["ok"] is ok, out


# --- plugin files -------------------------------------------------------------


def _frontmatter(path: Path) -> str:
    return path.read_text(encoding="utf-8").split("---\n")[1]


def _list_field(front: str, field: str) -> list[str]:
    """Read a YAML list field in block (- a) or flow ([a, b]) style."""
    match = re.search(rf"^{field}:[ \t]*(\[.*?\])?[ \t]*$((?:\n[ \t]+-.*)*)", front, re.M)
    if not match:
        return []
    if match.group(1):
        return [v.strip().strip("'\"") for v in match.group(1)[1:-1].split(",") if v.strip()]
    return [
        line.split("-", 1)[1].strip().strip("'\"")
        for line in match.group(2).splitlines()
        if line.strip()
    ]


PLUGIN_JSON = json.loads((PLUGIN / ".claude-plugin" / "plugin.json").read_text())
SKILL_FILES = [p for d in PLUGIN_JSON["skills"] for p in (PLUGIN / d).glob("*/SKILL.md")]
AGENT_FILES = sorted((PLUGIN / "agents").glob("*.md"))


def _rel(path: Path) -> str:
    return str(path.relative_to(PLUGIN))


def test_manifests() -> None:
    market = json.loads((REPO / ".claude-plugin" / "marketplace.json").read_text())
    assert PLUGIN_JSON["name"] == "sci"
    assert market["plugins"][0]["name"] == PLUGIN_JSON["name"]
    assert market["plugins"][0]["source"] == "./plugins/sci"
    assert PLUGIN_JSON["version"] == sciscape.PLUGIN_VERSION


def test_agent_wiring() -> None:
    """The validator misses these: an unlisted agent or a missing preloaded skill."""
    listed = sorted(PLUGIN_JSON["agents"])
    on_disk = sorted(f"./agents/{p.name}" for p in AGENT_FILES)
    assert listed == on_disk, "every agent file must be listed in plugin.json"
    names = {p.parent.name for p in SKILL_FILES}
    for agent in AGENT_FILES:
        entries = _list_field(_frontmatter(agent), "skills")
        assert entries, f"{agent.name} preloads no skill"
        for entry in entries:
            assert entry.removeprefix("sci:") in names, f"{agent.name}: {entry}"


def test_list_field_reader() -> None:
    assert _list_field("skills: [a, 'b']\n", "skills") == ["a", "b"]
    assert _list_field("skills:\n  - a\n  - b\nother: x\n", "skills") == ["a", "b"]


@pytest.mark.parametrize("path", SKILL_FILES, ids=_rel)
def test_skill_name_matches_folder(path: Path) -> None:
    match = re.search(r"^name:\s*(\S+)\s*$", _frontmatter(path), re.M)
    assert match is not None, path
    assert match.group(1) == path.parent.name, path


def test_injected_commands_are_valid_and_allowed() -> None:
    """Every !`...sciscape.py <cmd> <arg>` line names a real command and is pre-approved."""
    found = 0
    for path in SKILL_FILES:
        text = path.read_text(encoding="utf-8")
        allowed = _list_field(_frontmatter(path), "allowed-tools")
        for command in re.findall(r"^!`([^`]+)`\s*$", text, re.M):
            found += 1
            assert f"Bash({command})" in allowed, f"{path}: {command} is not pre-approved"
            match = re.search(r'sciscape\.py"? (\S+)(?: (\S+))?$', command)
            if not match:
                continue
            sub, arg = match.groups()
            assert sub in {"claim", "guide-text"}, path
            if sub == "guide-text":
                assert arg in sciscape.GUIDES, f"{path}: unknown guide {arg}"
    assert found >= 4


def test_reviewer_agent_gets_both_review_guides() -> None:
    """sciscape's review guide tells each reviewer to read The Reviewer first."""
    text = (PLUGIN / "agents" / "skills" / "review-guide" / "SKILL.md").read_text(encoding="utf-8")
    guides = re.findall(r"^!`[^`]+ guide-text (\S+)`\s*$", text, re.M)
    assert guides == ["review", "reviewer"]


def test_skill_and_agent_count() -> None:
    assert len(SKILL_FILES) + len(AGENT_FILES) == 10


@pytest.mark.parametrize("path", SKILL_FILES + AGENT_FILES, ids=_rel)
def test_skills_and_agents_are_thin(path: Path) -> None:
    text = path.read_text(encoding="utf-8")
    assert text.startswith("---\n"), path
    assert "description:" in _frontmatter(path), path
    assert len(text.splitlines()) < 100, f"{path} should stay plumbing only"
    for phrase in ("ASD-STE100", "falsifiable", "usefulness rating"):
        assert phrase not in text, f"{path} embeds guide text"


# --- Codex ------------------------------------------------------------------

CODEX_JSON = json.loads((PLUGIN / ".codex-plugin" / "plugin.json").read_text())
TERMS = PLUGIN / "codex" / "terms.md"
CLAUDE_COMMANDS = sorted((PLUGIN / "skills").glob("*/SKILL.md"))


def test_codex_manifests_match_claude() -> None:
    market = json.loads((REPO / ".agents" / "plugins" / "marketplace.json").read_text())
    claude_market = json.loads((REPO / ".claude-plugin" / "marketplace.json").read_text())
    entry = market["plugins"][0]
    assert market["name"] == claude_market["name"]
    assert entry["name"] == CODEX_JSON["name"] == PLUGIN_JSON["name"]
    assert entry["source"] == {"source": "local", "path": claude_market["plugins"][0]["source"]}
    for key in ("version", "description", "author", "homepage", "repository", "license"):
        assert CODEX_JSON[key] == PLUGIN_JSON[key], key
    for key in ("composerIcon", "logo"):
        assert (PLUGIN / CODEX_JSON["interface"][key]).is_file(), key


def test_codex_loads_the_claude_skills_and_hooks_unchanged() -> None:
    # The user-facing skills only: the agents' preload skills are Claude Code's.
    assert CODEX_JSON["skills"] == "./skills/" == PLUGIN_JSON["skills"][0] + "/"
    assert CODEX_JSON["hooks"] == ["./hooks/hooks.json", "./codex/hooks.json"]
    for path in CODEX_JSON["hooks"]:
        assert (PLUGIN / path).is_file(), path


def test_terms_cover_the_claude_syntax_the_skills_use() -> None:
    """Every Claude Code-only construct in the skills is explained for Codex."""
    terms = TERMS.read_text(encoding="utf-8")
    skills = "\n".join(p.read_text(encoding="utf-8") for p in CLAUDE_COMMANDS)
    script = Path(sciscape.__file__).read_text(encoding="utf-8")
    for construct, needle in (
        ("${CLAUDE_PLUGIN_ROOT}", "`${CLAUDE_PLUGIN_ROOT}` is `{plugin_root}`"),
        ("$ARGUMENTS", "`$ARGUMENTS`"),
        ("\n!`", "`` !`<command>` ``, alone on a line"),
        (": !`pwd`", "or inside one (``Project folder: !`pwd` ``)"),
        ("/sci:", "`/sci:<name>`"),
        ("sci:researcher", "sci:researcher"),
        ("sci:reviewer", "sci:reviewer"),
        ("SendMessage", "SendMessage"),
        ("restart Claude Code", "Restart Claude Code"),
        ("allowed-tools", "allowed-tools"),
        ("argument-hint", "argument-hint"),
    ):
        assert construct in skills + script, f"{construct} is no longer used; drop it"
        assert needle in terms, construct
    assert set(re.findall(r'sciscape\.py" (\S+)', terms)) == {"subagent-message"}


def _note(message: str) -> Path:
    """The agent note the message says to read, written as one shell word."""
    line = re.search(r"^1\. Read the file (.+), from below its front matter", message, re.M)
    assert line, message
    [path] = shlex.split(line[1])
    return Path(path)


def _commands(message: str) -> list[list[str]]:
    return [shlex.split(m) for m in re.findall(r"^\d\. Run: (.+)$", message, re.M)]


def test_subagent_message_starts_a_researcher_like_claude_code(
    tmp_path: Path, runs: Path, origin: str
) -> None:
    run(origin, tmp_path, "start")
    message = run(UNUSED, tmp_path, "subagent-message", "researcher", "--root", str(runs)).stdout
    assert _note(message) == (PLUGIN / "agents" / "researcher.md").resolve()
    assert message.rstrip().endswith("\n\nStart your sciscape run.")
    [command] = _commands(message)
    assert command[:3] == ["python3", str(SCRIPT.resolve()), "claim"]
    assert command[3:] == ["--root", str(runs.resolve())]
    # The command in the message gives the agent exactly what Claude Code's
    # preloaded run-prompt skill would.
    proc = subprocess.run(
        [sys.executable, *command[1:]], cwd="/", capture_output=True, text=True, timeout=TIMEOUT
    )
    assert proc.stdout.startswith(f"Run folder: {(runs / '1').resolve()}\n")


def test_subagent_message_passes_a_request_unchanged(tmp_path: Path, runs: Path) -> None:
    request = "Publish run 2, and don't `touch` $HOME.\n"
    message = run(
        UNUSED, tmp_path, "subagent-message", "researcher", "--root", str(runs),
        "--request-file", "-", stdin=request,
    ).stdout  # fmt: skip
    assert message.endswith("The message you were started with:\n\n" + request)
    assert "Start your sciscape run." not in message


def test_subagent_message_quotes_paths_for_the_shell(tmp_path: Path, origin: str) -> None:
    """A folder name with $, spaces or quotes reaches claim unchanged."""
    runs = tmp_path / '$lab `notes` "it\'s"' / "sci-runs"
    run(origin, tmp_path, "start", "--root", str(runs))
    message = run(UNUSED, tmp_path, "subagent-message", "researcher", "--root", str(runs)).stdout
    [line] = re.findall(r"^\d\. Run: (.+)$", message, re.M)
    proc = subprocess.run(
        line.replace("python3", shlex.quote(sys.executable), 1),
        shell=True, cwd="/", env={**os.environ, "lab": "wrong"},
        capture_output=True, text=True, timeout=TIMEOUT,
    )  # fmt: skip
    assert proc.stdout.startswith(f"Run folder: {(runs / '1').resolve()}\n"), proc.stderr


@pytest.mark.parametrize("option", ["--request-file", "--question-file"])
def test_stdin_is_read_as_utf8_whatever_the_locale(
    tmp_path: Path, runs: Path, origin: str, option: str
) -> None:
    text = "Publish run 2 — títle fix"
    args = (
        ("subagent-message", "researcher", "--root", str(runs))
        if option == "--request-file"
        else ("prompt",)
    )
    proc = subprocess.run(
        [sys.executable, str(SCRIPT), *args, option, "-"],
        cwd=tmp_path,
        env={
            **os.environ, "SCISCAPE_ORIGIN": origin, "NO_PROXY": "127.0.0.1",
            "no_proxy": "127.0.0.1", "LC_ALL": "C", "PYTHONUTF8": "0",
            "PYTHONIOENCODING": "", "PYTHONCOERCECLOCALE": "0",
        },
        input=text.encode("utf-8"),
        capture_output=True,
        timeout=TIMEOUT,
    )  # fmt: skip
    assert proc.returncode == 0, proc.stderr
    assert text in proc.stdout.decode("utf-8")


def test_stdin_that_is_not_utf8_is_an_error_not_a_traceback(tmp_path: Path, runs: Path) -> None:
    proc = subprocess.run(
        [sys.executable, str(SCRIPT), "subagent-message", "researcher", "--request-file", "-"],
        cwd=tmp_path, input=b"t\xedtle", capture_output=True, timeout=TIMEOUT,
    )  # fmt: skip
    assert proc.returncode == 1
    assert "UTF-8" in json.loads(proc.stderr)["error"]


def test_subagent_message_starts_a_reviewer(tmp_path: Path, runs: Path) -> None:
    make_draft(runs)
    review = json.loads(run(UNUSED, tmp_path, "review", "1", "--root", str(runs)).stdout)
    message = run(
        UNUSED, tmp_path, "subagent-message", "reviewer", "--task-file", review["task_file"]
    ).stdout
    assert _note(message) == (PLUGIN / "agents" / "reviewer.md").resolve()
    assert message.endswith("\n\n" + review["task"] + "\n")
    [command] = _commands(message)
    assert command[1:] == [str(SCRIPT.resolve()), "guide-text", "review"]


def test_subagent_message_reviewer_needs_a_task(tmp_path: Path) -> None:
    proc = run(UNUSED, tmp_path, "subagent-message", "reviewer")
    assert proc.returncode == 1
    assert "--task-file" in json.loads(proc.stderr)["error"]
