"""Offline tests. A local HTTP server stands in for sciscape.io."""

from __future__ import annotations

import contextlib
import http.server
import json
import os
import re
import stat
import subprocess
import sys
import tempfile
import textwrap
import threading
import time
import unittest
import unittest.mock
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
PLUGIN = REPO / "plugins" / "sci"
FIXTURES = REPO / "tests" / "fixtures"
SCRIPT = PLUGIN / "scripts" / "sciscape.py"
CAMPAIGN = "eea431f0a6a19dfae4ce3c15b8d50170c617e596c8ddf97c25bbafcd0631c0aa"
# A campaign that editors marked superseded by CAMPAIGN: its page offers
# CAMPAIGN's contribution prompt.
SUPERSEDED = "0123456789ab" + "c" * 52
TIMEOUT = 60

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


class _Handler(http.server.BaseHTTPRequestHandler):
    other_origin = ""  # set per server: a second site for cross-host redirects

    def do_GET(self) -> None:
        routes = {
            "/AGENTS.md": lambda: self._ok(_body("AGENTS.md")),
            f"/p/{CAMPAIGN}": lambda: self._ok(_body("campaign.html")),
            f"/p/{CAMPAIGN[:12]}": lambda: self._redirect(f"/p/{CAMPAIGN}"),
            f"/p/{SUPERSEDED}": lambda: self._ok(_body("campaign.html")),
            "/md/REVIEW.md": lambda: self._ok(_body("REVIEW.md")),
            "/md/VOTING.md": lambda: self._ok(_body("VOTING.md")),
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
def fake_site():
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


def run(
    origin: str, cwd: str, *args: str, stdin: str | None = None, env: dict[str, str] | None = None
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


def expected(origin: str, prompt: str, question: str | None) -> str:
    """The assembled prompt the script should write for this fake origin."""
    return sciscape.assemble(prompt, question, AGENTS_MD).replace(
        f"Source: {sciscape.DEFAULT_ORIGIN}/", f"Source: {origin}/", 1
    )


class TempDir(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.cwd = self.tmp.name
        self.runs = Path(self.cwd) / "sci-runs"

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def status(self) -> dict[int, dict[str, object]]:
        proc = run("http://unused", self.cwd, "status", "--no-check")
        return {row["run"]: row for row in json.loads(proc.stdout)["runs"]}

    def claim(self) -> str:
        return run("http://unused", self.cwd, "claim").stdout


class SigningKey(TempDir):
    """The plugin reports whether sci's default key exists, without reading it."""

    def setUp(self) -> None:
        super().setUp()
        self.home = Path(self.cwd) / "sci-home"
        self.home.mkdir()
        self.env = {"SCI_HOME": str(self.home)}

    def preflight_key(self) -> dict[str, object]:
        proc = run("http://unused", self.cwd, "preflight", env=self.env)
        return json.loads(proc.stdout).get("signing_key") or {}

    def claim_text(self) -> str:
        with fake_site() as origin:
            run(origin, self.cwd, "start")
        return run("http://unused", self.cwd, "claim", env=self.env).stdout

    def test_default_key(self) -> None:
        key = sciscape.signing_key  # run in-process for the path rules
        with unittest.mock.patch.dict(os.environ, self.env):
            self.assertEqual(key(), {"found": False, "path": str(self.home / "key.pem")})
            (self.home / "key.pem").write_text("unreadable by design\n")
            (self.home / "key.pem").chmod(0)  # existence alone counts; never opened
            try:
                self.assertTrue(key()["found"])
            finally:
                (self.home / "key.pem").chmod(0o600)

    def test_configured_key_path(self) -> None:
        custom = Path(self.cwd) / "elsewhere" / "lab.pem"
        custom.parent.mkdir()
        custom.write_text("x\n")
        (self.home / "key.pem").write_text("x\n")
        (self.home / "config.json").write_text(json.dumps({"key": str(custom)}))
        with unittest.mock.patch.dict(os.environ, self.env):
            self.assertEqual(sciscape.signing_key(), {"found": True, "path": str(custom)})
            custom.unlink()  # the configured key wins even when it is missing
            self.assertFalse(sciscape.signing_key()["found"])

    def test_agent_is_told_to_use_an_existing_key(self) -> None:
        (self.home / "key.pem").write_text("x\n")
        text = self.claim_text()
        self.assertIn("\n\nSigning key: set up.", text)
        self.assertIn("do not ask whether they have a signing key", text)
        self.assertNotIn(str(self.home), text)  # the agent needs no path

    def test_agent_is_told_when_there_is_no_key(self) -> None:
        text = self.claim_text()
        self.assertIn("\n\nSigning key: not set up yet.\n\nBelow", text)


class Extraction(unittest.TestCase):
    def test_fixtures_agree(self) -> None:
        self.assertTrue(EXPECTED_PROMPT.startswith("You are a researcher using SCI."))
        self.assertTrue(CAMPAIGN_PROMPT.startswith("You are a researcher using SCI."))
        self.assertIn(f"sci:sha256:{CAMPAIGN}", CAMPAIGN_PROMPT)

    def test_plain_prompt_is_the_template_block(self) -> None:
        self.assertEqual(sciscape.prompt_from_agents_md(AGENTS_MD), EXPECTED_PROMPT)

    def test_missing_template_fails(self) -> None:
        with self.assertRaises(sciscape.PluginError):
            sciscape.prompt_from_agents_md("# AGENTS\n\nNo template here.\n")

    def test_two_templates_fail(self) -> None:
        section = AGENTS_MD[AGENTS_MD.index("## Researcher prompt template") :]
        with self.assertRaises(sciscape.PluginError):
            sciscape.prompt_from_agents_md(AGENTS_MD + "\n" + section)

    def test_longer_fence_keeps_inner_code_blocks(self) -> None:
        body = "Line one.\n\n```sh\nsci check draft\n```\n\nLast line."
        page = (
            f"## Researcher prompt template\n\nPaste this.\n\n````text\n{body}\n````\n\n## Next\n"
        )
        self.assertEqual(sciscape.prompt_from_agents_md(page), body)

    def test_two_blocks_in_the_section_fail(self) -> None:
        page = "## Researcher prompt template\n\n```text\na\n```\n\n```text\nb\n```\n"
        with self.assertRaises(sciscape.PluginError):
            sciscape.prompt_from_agents_md(page)

    def test_campaign_prompt_is_the_whole_unescaped_pre_text(self) -> None:
        page = (FIXTURES / "campaign.html").read_text(encoding="utf-8")
        self.assertEqual(sciscape.prompt_from_campaign_page(page), CAMPAIGN_PROMPT)

    def test_pre_newline_after_start_tag_is_dropped(self) -> None:
        page = '<pre class="research-launch-box">\nYou are a researcher.</pre>'
        self.assertEqual(sciscape.prompt_from_campaign_page(page), "You are a researcher.")

    def test_page_without_prompt_fails(self) -> None:
        for page in ("<button data-copy-prompt='x'>Copy</button>", '<pre class="code">x</pre>'):
            with self.assertRaises(sciscape.PluginError):
                sciscape.prompt_from_campaign_page(page)

    def test_conflicting_prompts_fail(self) -> None:
        page = (
            '<pre class="research-launch-box">a</pre><pre class="contribution-prompt-text">b</pre>'
        )
        with self.assertRaises(sciscape.PluginError):
            sciscape.prompt_from_campaign_page(page)

    def test_campaign_id_forms(self) -> None:
        for value in (
            CAMPAIGN,
            CAMPAIGN[:12],
            f"sha256:{CAMPAIGN}",
            f"sci:sha256:{CAMPAIGN}",
            f"https://sciscape.io/p/{CAMPAIGN}#cited-by",
            CAMPAIGN.upper(),
        ):
            self.assertTrue(CAMPAIGN.startswith(sciscape.campaign_id(value)))
        for bad in ("not a digest", CAMPAIGN[:11]):
            with self.assertRaises(sciscape.PluginError):
                sciscape.campaign_id(bad)


class Assembly(unittest.TestCase):
    def test_order_and_exactness(self) -> None:
        text = sciscape.assemble(EXPECTED_PROMPT, "  Does X hold?\n", "# Guide\n")
        self.assertTrue(text.startswith(EXPECTED_PROMPT + "\n\nDoes X hold?\n\nSource: "))
        self.assertTrue(text.endswith("/AGENTS.md\n\n# Guide\n"))

    def test_no_question(self) -> None:
        for question in (None, "", "  \n"):
            text = sciscape.assemble(EXPECTED_PROMPT, question, "# Guide\n")
            self.assertTrue(text.startswith(EXPECTED_PROMPT + "\n\nSource: "))


class Fetching(TempDir):
    def test_same_site_redirect_is_followed(self) -> None:
        with fake_site() as origin:
            proc = run(origin, self.cwd, "start", "--campaign", CAMPAIGN[:12])
        self.assertEqual(proc.returncode, 0, proc.stderr)
        record = json.loads((self.runs / "1" / "run.json").read_text())
        self.assertEqual(record["campaign"], CAMPAIGN)  # full digest, not the prefix

    def test_campaign_records_the_id_the_prompt_cites(self) -> None:
        with fake_site() as origin:
            proc = run(origin, self.cwd, "start", "--campaign", SUPERSEDED)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        record = json.loads((self.runs / "1" / "run.json").read_text())
        self.assertEqual(record["campaign"], CAMPAIGN)  # the replacement, not the page fetched

    def test_cross_site_redirect_is_refused(self) -> None:
        with fake_site() as origin:
            proc = run(origin, self.cwd, "guide-text", "publishing")
        self.assertEqual(proc.returncode, 1)
        self.assertEqual(proc.stdout, "")
        self.assertIn("redirected to another site", proc.stderr)

    def test_bad_bodies_are_clean_errors(self) -> None:
        with fake_site() as origin:
            for route in ("/short", "/latin1"):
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
                self.assertIn("PluginError", proc.stdout, route + proc.stderr)
                self.assertNotIn("Traceback", proc.stderr)

    def test_fetch_failure_is_an_error_not_a_fallback(self) -> None:
        with fake_site() as origin:
            proc = run(origin, self.cwd, "start", "--campaign", "0" * 64)
        self.assertEqual(proc.returncode, 1)
        self.assertIn("HTTP 404", proc.stderr)
        self.assertFalse(self.runs.exists())


class Starting(TempDir):
    def test_start_writes_identical_prompts(self) -> None:
        with fake_site() as origin:
            proc = run(
                origin,
                self.cwd,
                "start",
                "--agents",
                "3",
                "--question-file",
                "-",
                stdin='Does X hold? It\'s "quoted" -v $HOME `x`\n',
            )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        out = json.loads(proc.stdout)
        self.assertEqual(out["root"], str(self.runs.resolve()))
        runs = [Path(p) for p in out["runs"]]
        self.assertEqual([p.name for p in runs], ["1", "2", "3"])
        prompts = {(p / "prompt.txt").read_text(encoding="utf-8") for p in runs}
        self.assertEqual(len(prompts), 1)
        question = 'Does X hold? It\'s "quoted" -v $HOME `x`'
        self.assertEqual(prompts.pop(), expected(origin, EXPECTED_PROMPT, question))
        self.assertEqual(json.loads((runs[0] / "run.json").read_text())["question"], question)

    def test_question_file_path(self) -> None:
        qfile = Path(self.cwd) / "q.txt"
        qfile.write_text("Is café → 日本 fine?\n", encoding="utf-8")
        with fake_site() as origin:
            proc = run(origin, self.cwd, "start", "--question-file", str(qfile))
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn(
            "Is café → 日本 fine?", (self.runs / "1" / "prompt.txt").read_text(encoding="utf-8")
        )

    def test_campaign_run_has_campaign_prompt_and_agents_md(self) -> None:
        with fake_site() as origin:
            proc = run(
                origin,
                self.cwd,
                "start",
                "--campaign",
                f"sci:sha256:{CAMPAIGN}",
                "--question",
                "Which subquestion?",
            )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        prompt = (self.runs / "1" / "prompt.txt").read_text(encoding="utf-8")
        self.assertEqual(prompt, expected(origin, CAMPAIGN_PROMPT, "Which subquestion?"))
        self.assertTrue(prompt.endswith(AGENTS_MD))
        self.assertEqual(
            json.loads((self.runs / "1" / "run.json").read_text())["campaign"], CAMPAIGN
        )

    def test_start_numbers_continue(self) -> None:
        with fake_site() as origin:
            run(origin, self.cwd, "start")
            proc = run(origin, self.cwd, "start", "--agents", "2")
        self.assertEqual([Path(p).name for p in json.loads(proc.stdout)["runs"]], ["2", "3"])

    def test_absolute_root_works_from_anywhere(self) -> None:
        elsewhere = Path(self.cwd) / "sub"
        elsewhere.mkdir()
        with fake_site() as origin:
            run(origin, str(elsewhere), "start", "--root", str(self.runs))
        self.assertTrue((self.runs / "1" / "prompt.txt").is_file())
        self.assertTrue(self.claim().startswith(f"Run folder: {(self.runs / '1').resolve()}"))


class Claiming(TempDir):
    def test_each_claim_gets_its_own_run_and_exact_prompt(self) -> None:
        with fake_site() as origin:
            run(origin, self.cwd, "start", "--agents", "2", "--question", "Does X hold?")
        texts = [self.claim(), self.claim(), self.claim()]
        for number, text in ((1, texts[0]), (2, texts[1])):
            prompt = (self.runs / str(number) / "prompt.txt").read_text(encoding="utf-8")
            self.assertTrue(
                text.startswith(f"Run folder: {(self.runs / str(number)).resolve()}\n\n")
            )
            self.assertTrue(text.endswith("the prompt links.\n\n" + prompt))
        self.assertIn("No sciscape run is waiting", texts[2])
        self.assertIn("/sci:research", texts[2])

    def test_parallel_claims_never_share_a_run(self) -> None:
        """Processes wait on a start file, then claim at the same moment."""
        with fake_site() as origin:
            run(origin, self.cwd, "start", "--agents", "8")
        go = Path(self.cwd) / "go"
        waiter = textwrap.dedent(f"""
            import os, sys, time
            sys.path.insert(0, {str(PLUGIN / "scripts")!r})
            import sciscape
            from pathlib import Path
            while not os.path.exists({str(go)!r}):
                time.sleep(0.001)
            run = sciscape.claim(Path({str(self.runs)!r}))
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
        self.assertEqual(sorted(claimed, key=int), [str(n) for n in range(1, 9)])
        self.assertEqual(results.count("none"), 4)

    def test_latest_dispatch_is_claimed_first(self) -> None:
        with fake_site() as origin:
            run(origin, self.cwd, "start", "--question", "Old question")
            proc = run(origin, self.cwd, "start", "--question", "New question")
        self.assertEqual(json.loads(proc.stdout)["abandoned"], [])  # run 1 is not stale yet
        first = self.claim()
        self.assertTrue(first.startswith(f"Run folder: {(self.runs / '2').resolve()}"))
        self.assertIn("New question", first)
        self.assertIn("Old question", self.claim())  # the leftover is still claimable

    def test_stale_runs_are_abandoned_and_skipped(self) -> None:
        with fake_site() as origin:
            run(origin, self.cwd, "start", "--question", "Old question")
            old = time.time_ns() - (sciscape.STALE_SECONDS + 5) * 1_000_000_000
            (self.runs / "1" / "pending").write_text(f"{old}\n")
            self.assertEqual(self.status()[1]["state"], "not started")
            self.assertIn("No sciscape run is waiting", self.claim())  # stale: never claimed
            proc = run(origin, self.cwd, "start", "--question", "New question")
        self.assertEqual(json.loads(proc.stdout)["abandoned"], [1])
        self.assertFalse((self.runs / "1" / "pending").exists())
        self.assertTrue((self.runs / "1" / "abandoned").exists())
        states = {n: row["state"] for n, row in self.status().items()}
        self.assertEqual(states, {1: "not started", 2: "starting"})

    def test_reopen_targets_the_reopened_run(self) -> None:
        with fake_site() as origin:
            run(origin, self.cwd, "start", "--agents", "3")
        for _ in range(3):
            self.claim()
        run("http://unused", self.cwd, "reopen", "2")
        run("http://unused", self.cwd, "reopen", "1")
        self.assertTrue(self.claim().startswith(f"Run folder: {(self.runs / '1').resolve()}"))
        self.assertTrue(self.claim().startswith(f"Run folder: {(self.runs / '2').resolve()}"))

    def test_reopen_an_abandoned_run(self) -> None:
        with fake_site() as origin:
            run(origin, self.cwd, "start")
        (self.runs / "1" / "pending").rename(self.runs / "1" / "abandoned")
        self.assertEqual(self.status()[1]["state"], "not started")
        self.assertEqual(run("http://unused", self.cwd, "reopen", "1").returncode, 0)
        self.assertFalse((self.runs / "1" / "abandoned").exists())
        self.assertEqual(self.status()[1]["state"], "starting")
        self.assertTrue(self.claim().startswith("Run folder: "))
        self.assertEqual(run("http://unused", self.cwd, "reopen", "9").returncode, 1)

    def test_failed_delivery_puts_the_run_back(self) -> None:
        with fake_site() as origin:
            run(origin, self.cwd, "start", "--question", "x")
        proc = subprocess.Popen(  # the reader goes away before the prompt is written
            [sys.executable, str(SCRIPT), "claim"],
            cwd=self.cwd,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
        )
        assert proc.stdout is not None
        proc.stdout.close()
        proc.wait(timeout=TIMEOUT)
        self.assertNotEqual(proc.returncode, 0)
        self.assertTrue((self.runs / "1" / "pending").exists())
        self.assertFalse((self.runs / "1" / "claimed").exists())
        self.assertTrue(self.claim().startswith("Run folder: "))  # still claimable

    def test_non_ascii_prompt_prints_whatever_the_locale(self) -> None:
        with fake_site() as origin:
            run(origin, self.cwd, "start", "--question", "Is x → y? 日本")
        proc = subprocess.run(
            [sys.executable, str(SCRIPT), "claim"],
            cwd=self.cwd,
            capture_output=True,
            timeout=TIMEOUT,
            env={**os.environ, "PYTHONIOENCODING": "cp1252"},
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("Is x → y? 日本", proc.stdout.decode("utf-8"))
        self.assertTrue((self.runs / "1" / "claimed").exists())

    def test_stray_folders_and_bad_files_do_not_crash(self) -> None:
        with fake_site() as origin:
            run(origin, self.cwd, "start")
        (self.runs / "²").mkdir()
        (self.runs / "notes").mkdir()
        (self.runs / "7").mkdir()
        (self.runs / "7" / "run.json").write_text("[]")
        for args in (("status", "--no-check"), ("claim",)):
            proc = run("http://unused", self.cwd, *args)
            self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(sorted(self.status()), [1, 7])


class Reviewing(TempDir):
    def make_draft(self, number: int = 1) -> Path:
        draft = self.runs / str(number) / "draft"
        draft.mkdir(parents=True)
        (draft / "sci.json").write_text('{"title": "A tested claim"}', encoding="utf-8")
        return draft

    def test_reviews_get_their_own_folders_outside_the_run(self) -> None:
        with fake_site() as origin:
            run(origin, self.cwd, "start")
        self.assertEqual(run("http://unused", self.cwd, "review", "1").returncode, 1)  # no draft
        self.assertEqual(run("http://unused", self.cwd, "review", "").returncode, 1)
        draft = self.make_draft()
        first = json.loads(run("http://unused", self.cwd, "review", "1").stdout)
        second = json.loads(run("http://unused", self.cwd, "review", str(draft)).stdout)
        reviews = (Path(self.cwd) / "sci-reviews").resolve()
        self.assertEqual(Path(first["review_dir"]), reviews / "1-1")
        self.assertEqual(Path(second["review_dir"]), reviews / "1-2")
        self.assertEqual(
            first["task"],
            f"Review the unsigned SCI draft at {draft.resolve()}. "
            f"Work in {reviews / '1-1'} and store your review files there.",
        )
        self.assertEqual(Path(first["task_file"]).read_text(encoding="utf-8"), first["task"] + "\n")
        self.assertFalse(any(p.name.startswith("review") for p in (self.runs / "1").iterdir()))

    def test_an_empty_review_folder_is_reused(self) -> None:
        self.make_draft()
        (Path(self.cwd) / "sci-reviews" / "1-1").mkdir(parents=True)
        out = json.loads(run("http://unused", self.cwd, "review", "1").stdout)
        self.assertTrue(out["review_dir"].endswith("1-1"))

    def test_status_states_and_review_verdicts(self) -> None:
        with fake_site() as origin:
            run(origin, self.cwd, "start", "--agents", "3")
        self.claim()
        self.claim()
        self.make_draft(1)
        self.make_draft(2)
        reviews = Path(self.cwd) / "sci-reviews"
        for number in (2, 10):
            folder = reviews / f"2-{number}" / "review"
            folder.mkdir(parents=True)
            key = "verdict" if number == 2 else "disposition"
            (folder / "report.json").write_text(json.dumps({key: f"v{number}"}))
        rows = self.status()
        self.assertEqual(rows[1]["state"], "draft")
        self.assertEqual(rows[1]["title"], "A tested claim")
        self.assertEqual(rows[2]["state"], "reviewed")
        reviews = rows[2]["reviews"]
        assert isinstance(reviews, list)
        self.assertEqual([r["verdict"] for r in reviews], ["v2", "v10"])  # numeric order
        self.assertEqual(rows[3]["state"], "starting")

    def test_status_check_results(self) -> None:
        self.make_draft()
        bin_dir = Path(self.cwd) / "bin"
        bin_dir.mkdir()
        fake = bin_dir / "sci"
        fake.write_text(
            '#!/bin/sh\necho \'{"status": "error", "errors": [1, 2], "warnings": [3]}\'\n'
        )
        fake.chmod(fake.stat().st_mode | stat.S_IEXEC)
        path = f"{bin_dir}{os.pathsep}{os.environ.get('PATH', '')}"
        proc = run("http://unused", self.cwd, "status", env={"PATH": path})
        row = json.loads(proc.stdout)["runs"][0]
        self.assertEqual((row["check"], row["errors"], row["warnings"]), ("error", 2, 1))
        proc = run("http://unused", self.cwd, "status", env={"PATH": str(Path(self.cwd) / "empty")})
        self.assertEqual(json.loads(proc.stdout)["runs"][0]["check"], "sci not installed")


class GuidesAndPreflight(TempDir):
    def test_guide_text_is_source_line_plus_guide(self) -> None:
        with fake_site() as origin:
            for name, fixture in (("voting", "VOTING.md"), ("review", "REVIEW.md")):
                proc = run(origin, self.cwd, "guide-text", name)
                self.assertEqual(proc.returncode, 0, proc.stderr)
                path = sciscape.GUIDES[name]
                self.assertEqual(
                    proc.stdout, f"Source: {origin}{path}\n\n" + _body(fixture).decode()
                )
            proc = run(origin, self.cwd, "guide-text", "campaigns")
            self.assertTrue(proc.stdout.endswith("# Campaigns and shared workflows\n\nFixture.\n"))
        self.assertFalse(self.runs.exists())

    def test_preflight_reports_missing_sci(self) -> None:
        empty = Path(self.cwd) / "empty"
        empty.mkdir()
        proc = run("http://unused", self.cwd, "preflight", env={"PATH": str(empty)})
        out = json.loads(proc.stdout)
        self.assertFalse(out["ok"])
        self.assertIn("not installed", out["problem"])
        self.assertIn("help", out)  # neither uv nor pipx: explain, no command

    def test_preflight_accepts_a_recent_sci(self) -> None:
        bin_dir = Path(self.cwd) / "bin"
        bin_dir.mkdir()
        fake = bin_dir / "sci"
        fake.write_text("#!/bin/sh\necho 'sci 0.4.0 (pysci 0.4.0, SCI protocol 0.1)'\n")
        fake.chmod(fake.stat().st_mode | stat.S_IEXEC)
        out = json.loads(
            run("http://unused", self.cwd, "preflight", env={"PATH": str(bin_dir)}).stdout
        )
        self.assertTrue(out["ok"], out)
        fake.write_text("#!/bin/sh\necho 'sci 0.3.9 (pysci 0.3.9, SCI protocol 0.1)'\n")
        out = json.loads(
            run("http://unused", self.cwd, "preflight", env={"PATH": str(bin_dir)}).stdout
        )
        self.assertFalse(out["ok"])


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


class PluginFiles(unittest.TestCase):
    plugin = json.loads((PLUGIN / ".claude-plugin" / "plugin.json").read_text())

    def skill_files(self) -> list[Path]:
        return [p for d in self.plugin["skills"] for p in (PLUGIN / d).glob("*/SKILL.md")]

    def test_manifests(self) -> None:
        market = json.loads((REPO / ".claude-plugin" / "marketplace.json").read_text())
        self.assertEqual(self.plugin["name"], "sci")
        self.assertEqual(market["plugins"][0]["name"], self.plugin["name"])
        self.assertEqual(market["plugins"][0]["source"], "./plugins/sci")
        self.assertEqual(self.plugin["version"], sciscape.PLUGIN_VERSION)

    def test_agent_wiring(self) -> None:
        """The validator misses these: an unlisted agent or a missing preloaded skill."""
        listed = sorted(self.plugin["agents"])
        on_disk = sorted(f"./agents/{p.name}" for p in (PLUGIN / "agents").glob("*.md"))
        self.assertEqual(listed, on_disk, "every agent file must be listed in plugin.json")
        names = {p.parent.name for p in self.skill_files()}
        for agent in (PLUGIN / "agents").glob("*.md"):
            entries = _list_field(_frontmatter(agent), "skills")
            self.assertTrue(entries, f"{agent.name} preloads no skill")
            for entry in entries:
                self.assertIn(entry.removeprefix("sci:"), names, f"{agent.name}: {entry}")

    def test_list_field_reader(self) -> None:
        self.assertEqual(_list_field("skills: [a, 'b']\n", "skills"), ["a", "b"])
        self.assertEqual(_list_field("skills:\n  - a\n  - b\nother: x\n", "skills"), ["a", "b"])

    def test_skill_names_match_folders(self) -> None:
        for path in self.skill_files():
            match = re.search(r"^name:\s*(\S+)\s*$", _frontmatter(path), re.M)
            assert match is not None, path
            self.assertEqual(match.group(1), path.parent.name, path)

    def test_injected_commands_are_valid_and_allowed(self) -> None:
        """Every !`...sciscape.py <cmd> <arg>` line names a real command and is pre-approved."""
        found = 0
        for path in self.skill_files():
            text = path.read_text(encoding="utf-8")
            allowed = _list_field(_frontmatter(path), "allowed-tools")
            for command in re.findall(r"^!`([^`]+)`\s*$", text, re.M):
                found += 1
                self.assertIn(f"Bash({command})", allowed, f"{path}: {command} is not pre-approved")
                match = re.search(r'sciscape\.py"? (\S+)(?: (\S+))?$', command)
                if not match:
                    continue
                sub, arg = match.groups()
                self.assertIn(sub, {"claim", "guide-text"}, path)
                if sub == "guide-text":
                    self.assertIn(arg, sciscape.GUIDES, f"{path}: unknown guide {arg}")
        self.assertGreaterEqual(found, 4)

    def test_skills_and_agents_are_thin(self) -> None:
        files = self.skill_files() + list((PLUGIN / "agents").glob("*.md"))
        self.assertEqual(len(files), 10)
        for path in files:
            text = path.read_text(encoding="utf-8")
            self.assertTrue(text.startswith("---\n"), path)
            self.assertIn("description:", _frontmatter(path), path)
            self.assertLess(len(text.splitlines()), 100, f"{path} should stay plumbing only")
            for phrase in ("ASD-STE100", "falsifiable", "usefulness rating"):
                self.assertNotIn(phrase, text, f"{path} embeds guide text")


if __name__ == "__main__":
    unittest.main()
