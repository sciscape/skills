"""Offline tests. A local HTTP server stands in for sciscape.io."""

from __future__ import annotations

import contextlib
import http.server
import json
import os
import re
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "tests" / "fixtures"
SCRIPT = ROOT / "scripts" / "sciscape.py"
CAMPAIGN = "eea431f0a6a19dfae4ce3c15b8d50170c617e596c8ddf97c25bbafcd0631c0aa"

sys.path.insert(0, str(ROOT / "scripts"))
import sciscape  # noqa: E402

ROUTES = {
    "/AGENTS.md": "AGENTS.md",
    f"/p/{CAMPAIGN}": "campaign.html",
    "/md/REVIEW.md": "REVIEW.md",
    "/md/VOTING.md": "VOTING.md",
}


class _Handler(http.server.BaseHTTPRequestHandler):
    def do_GET(self) -> None:  # noqa: N802
        name = ROUTES.get(self.path)
        if name is None:
            self.send_error(404)
            return
        body = (FIXTURES / name).read_bytes()
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args: object) -> None:
        pass


@contextlib.contextmanager
def fake_site():
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}"
    finally:
        server.shutdown()
        server.server_close()


def run(origin: str, cwd: str, *args: str) -> subprocess.CompletedProcess[str]:
    env = {**os.environ, "SCISCAPE_ORIGIN": origin, "NO_PROXY": "127.0.0.1", "no_proxy": "127.0.0.1"}
    return subprocess.run(
        [sys.executable, str(SCRIPT), *args], cwd=cwd, env=env, capture_output=True, text=True
    )


AGENTS_MD = (FIXTURES / "AGENTS.md").read_text(encoding="utf-8")
EXPECTED_PROMPT = re.search(
    r"## Researcher prompt template\n\n.*?\n\n```text\n(.*?)\n```", AGENTS_MD, re.S
).group(1)


class Extraction(unittest.TestCase):
    def test_plain_prompt_is_the_template_block(self) -> None:
        self.assertEqual(sciscape.prompt_from_agents_md(AGENTS_MD), EXPECTED_PROMPT)
        self.assertTrue(EXPECTED_PROMPT.startswith("You are a researcher using SCI."))

    def test_missing_template_fails(self) -> None:
        with self.assertRaises(sciscape.PluginError):
            sciscape.prompt_from_agents_md("# AGENTS\n\nNo template here.\n")

    def test_two_templates_fail(self) -> None:
        section = AGENTS_MD[AGENTS_MD.index("## Researcher prompt template") :]
        with self.assertRaises(sciscape.PluginError):
            sciscape.prompt_from_agents_md(AGENTS_MD + "\n" + section)

    def test_campaign_prompt_is_unescaped_button_text(self) -> None:
        page = (FIXTURES / "campaign.html").read_text(encoding="utf-8")
        prompt = sciscape.prompt_from_campaign_page(page)
        self.assertIn("Help me contribute one result to this campaign.", prompt)
        self.assertIn(f"sci:sha256:{CAMPAIGN}", prompt)
        self.assertIn('"What low-dimensional structure', prompt)  # &quot; unescaped
        self.assertNotIn("&quot;", prompt)

    def test_page_without_prompt_fails(self) -> None:
        with self.assertRaises(sciscape.PluginError):
            sciscape.prompt_from_campaign_page("<button data-copy-url='x'>Copy</button>")

    def test_conflicting_prompts_fail(self) -> None:
        page = '<button data-copy-prompt="a"></button><button data-copy-prompt="b"></button>'
        with self.assertRaises(sciscape.PluginError):
            sciscape.prompt_from_campaign_page(page)

    def test_campaign_id_forms(self) -> None:
        for value in (
            CAMPAIGN,
            f"sha256:{CAMPAIGN}",
            f"sci:sha256:{CAMPAIGN}",
            f"https://sciscape.io/p/{CAMPAIGN}#cited-by",
            CAMPAIGN.upper(),
        ):
            self.assertEqual(sciscape.campaign_id(value), CAMPAIGN)
        with self.assertRaises(sciscape.PluginError):
            sciscape.campaign_id("not a digest")


class Assembly(unittest.TestCase):
    def test_order_and_exactness(self) -> None:
        text = sciscape.assemble(EXPECTED_PROMPT, "Does X hold?", "# Guide\n")
        self.assertTrue(text.startswith(EXPECTED_PROMPT + "\n\nDoes X hold?\n\nSource: "))
        self.assertTrue(text.endswith("/AGENTS.md\n\n# Guide\n"))

    def test_no_question(self) -> None:
        text = sciscape.assemble(EXPECTED_PROMPT, None, "# Guide\n")
        self.assertTrue(text.startswith(EXPECTED_PROMPT + "\n\nSource: "))


class Commands(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.cwd = self.tmp.name

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_start_writes_identical_prompts(self) -> None:
        with fake_site() as origin:
            proc = run(origin, self.cwd, "start", "--agents", "3", "--question", "Does X hold?")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        runs = [Path(p) for p in json.loads(proc.stdout)["runs"]]
        self.assertEqual([p.name for p in runs], ["1", "2", "3"])
        prompts = {(p / "prompt.txt").read_text(encoding="utf-8") for p in runs}
        self.assertEqual(len(prompts), 1)
        prompt = prompts.pop()
        self.assertTrue(prompt.startswith(EXPECTED_PROMPT + "\n\nDoes X hold?\n\n"))
        self.assertTrue(prompt.endswith(AGENTS_MD if AGENTS_MD.endswith("\n") else AGENTS_MD + "\n"))

    def test_start_numbers_continue(self) -> None:
        with fake_site() as origin:
            run(origin, self.cwd, "start")
            proc = run(origin, self.cwd, "start", "--agents", "2")
        self.assertEqual([Path(p).name for p in json.loads(proc.stdout)["runs"]], ["2", "3"])

    def test_campaign_prompt(self) -> None:
        with fake_site() as origin:
            proc = run(origin, self.cwd, "prompt", "--campaign", f"sci:sha256:{CAMPAIGN}")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        page = (FIXTURES / "campaign.html").read_text(encoding="utf-8")
        self.assertTrue(proc.stdout.startswith(sciscape.prompt_from_campaign_page(page)))

    def test_fetch_failure_is_an_error_not_a_fallback(self) -> None:
        with fake_site() as origin:
            proc = run(origin, self.cwd, "start", "--campaign", "0" * 64)
        self.assertEqual(proc.returncode, 1)
        self.assertIn("HTTP 404", proc.stderr)
        self.assertFalse((Path(self.cwd) / "sci-runs").exists())

    def test_guide_text_and_review_and_status(self) -> None:
        with fake_site() as origin:
            proc = run(origin, self.cwd, "guide-text", "voting")
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertEqual(
                proc.stdout,
                f"Source: {origin}/md/VOTING.md\n\n"
                + (FIXTURES / "VOTING.md").read_text(encoding="utf-8"),
            )
            self.assertFalse((Path(self.cwd) / "sci-runs").exists())

            run(origin, self.cwd, "start")
            draft = Path(self.cwd) / "sci-runs" / "1" / "draft"
            self.assertEqual(run(origin, self.cwd, "review", "1").returncode, 1)  # no draft yet
            draft.mkdir()
            (draft / "sci.json").write_text('{"title": "A tested claim"}', encoding="utf-8")

            first = json.loads(run(origin, self.cwd, "review", "1").stdout)
            second = json.loads(run(origin, self.cwd, "review", str(draft)).stdout)
        self.assertTrue(first["review_dir"].endswith("/review"))
        self.assertTrue(second["review_dir"].endswith("/review-2"))
        self.assertTrue(Path(first["review_dir"]).is_dir())
        self.assertEqual(
            first["task"],
            f"Review the unsigned SCI draft at {draft.resolve()}. "
            f"Write your review files in {first['review_dir']}/.",
        )
        self.assertEqual(Path(first["task_file"]).read_text(encoding="utf-8"), first["task"] + "\n")
        self.assertTrue(second["task"].endswith(f"{second['review_dir']}/."))
        self.assertEqual([p.name for p in Path(first["review_dir"]).iterdir()], ["task.txt"])

        Path(first["review_dir"], "report.json").write_text('{"verdict": "approve"}', encoding="utf-8")
        status = json.loads(run("http://unused", self.cwd, "status", "--no-check").stdout)
        rows = {row["run"]: row for row in status["runs"]}
        self.assertEqual(rows[1]["state"], "reviewed")
        self.assertEqual(rows[1]["title"], "A tested claim")
        self.assertEqual(rows[1]["reviews"][0]["verdict"], "approve")


class Claiming(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.cwd = self.tmp.name

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def claim(self) -> str:
        return run("http://unused", self.cwd, "claim").stdout

    def test_each_claim_gets_its_own_run_and_exact_prompt(self) -> None:
        with fake_site() as origin:
            run(origin, self.cwd, "start", "--agents", "2", "--question", "Does X hold?")
        runs = Path(self.cwd) / "sci-runs"
        first, second, third = self.claim(), self.claim(), self.claim()
        for number, text in ((1, first), (2, second)):
            prompt = (runs / str(number) / "prompt.txt").read_text(encoding="utf-8")
            self.assertTrue(text.startswith(f"Run folder: {(runs / str(number)).resolve()}\n\n"))
            self.assertTrue(text.endswith("exactly as pasted:\n\n" + prompt))
        self.assertIn("No sciscape run is waiting", third)
        self.assertIn("/sciscape:research", third)

    def test_parallel_claims_never_share_a_run(self) -> None:
        with fake_site() as origin:
            run(origin, self.cwd, "start", "--agents", "8")
        env = {**os.environ, "SCISCAPE_ORIGIN": "http://unused"}
        procs = [
            subprocess.Popen(
                [sys.executable, str(SCRIPT), "claim"], cwd=self.cwd, env=env,
                stdout=subprocess.PIPE, text=True,
            )
            for _ in range(10)
        ]
        outputs = [p.communicate()[0] for p in procs]
        folders = [o.splitlines()[0] for o in outputs if o.startswith("Run folder: ")]
        self.assertEqual(len(folders), 8)
        self.assertEqual(len(set(folders)), 8)
        self.assertEqual(sum("No sciscape run is waiting" in o for o in outputs), 2)

    def test_new_dispatch_abandons_unstarted_runs(self) -> None:
        with fake_site() as origin:
            run(origin, self.cwd, "start", "--question", "Old question")
            proc = run(origin, self.cwd, "start", "--question", "New question")
        self.assertEqual(json.loads(proc.stdout)["abandoned"], [1])
        text = self.claim()
        self.assertIn("sci-runs/2\n", text.splitlines()[0] + "\n")
        self.assertIn("New question", text)
        self.assertNotIn("Old question", text)
        status = json.loads(run("http://unused", self.cwd, "status", "--no-check").stdout)
        states = {row["run"]: row["state"] for row in status["runs"]}
        self.assertEqual(states, {1: "not started", 2: "working"})

    def test_reopen_lets_a_new_agent_claim_the_run(self) -> None:
        with fake_site() as origin:
            run(origin, self.cwd, "start")
        self.claim()
        self.assertIn("No sciscape run is waiting", self.claim())
        self.assertEqual(run("http://unused", self.cwd, "reopen", "1").returncode, 0)
        status = json.loads(run("http://unused", self.cwd, "status", "--no-check").stdout)
        self.assertEqual(status["runs"][0]["state"], "starting")
        self.assertTrue(self.claim().startswith("Run folder: "))
        self.assertEqual(run("http://unused", self.cwd, "reopen", "9").returncode, 1)


class PluginFiles(unittest.TestCase):
    def test_manifests(self) -> None:
        plugin = json.loads((ROOT / ".claude-plugin" / "plugin.json").read_text())
        market = json.loads((ROOT / ".claude-plugin" / "marketplace.json").read_text())
        self.assertEqual(plugin["name"], "sciscape")
        self.assertEqual(market["plugins"][0]["name"], plugin["name"])
        self.assertEqual(market["plugins"][0]["source"], "./")
        self.assertEqual(plugin["version"], sciscape.PLUGIN_VERSION)

    def test_agent_wiring(self) -> None:
        """The validator misses these: an unlisted agent or a missing preloaded skill."""
        plugin = json.loads((ROOT / ".claude-plugin" / "plugin.json").read_text())
        listed = sorted(plugin["agents"])
        on_disk = sorted(f"./agents/{p.name}" for p in (ROOT / "agents").glob("*.md"))
        self.assertEqual(listed, on_disk, "every agent file must be listed in plugin.json")
        skill_dirs = [ROOT / d.removeprefix("./") for d in plugin["skills"]]
        names = {p.parent.name for d in skill_dirs for p in d.glob("*/SKILL.md")}
        for agent in (ROOT / "agents").glob("*.md"):
            front = agent.read_text(encoding="utf-8").split("---\n")[1]
            for entry in re.findall(r"^\s+-\s+(\S+)\s*$", front, re.M):
                self.assertIn(entry.removeprefix("sciscape:"), names, f"{agent.name}: {entry}")

    def test_skills_and_agents_are_thin(self) -> None:
        files = (
            list((ROOT / "skills").glob("*/SKILL.md"))
            + list((ROOT / "agents" / "skills").glob("*/SKILL.md"))
            + list((ROOT / "agents").glob("*.md"))
        )
        self.assertEqual(len(files), 10)
        for path in files:
            text = path.read_text(encoding="utf-8")
            self.assertTrue(text.startswith("---\n"), path)
            front = text.split("---\n")[1]
            self.assertIn("description:", front, path)
            self.assertLess(len(text.splitlines()), 80, f"{path} should stay plumbing only")
            for phrase in ("ASD-STE100", "falsifiable", "usefulness rating"):
                self.assertNotIn(phrase, text, f"{path} embeds guide text")


if __name__ == "__main__":
    unittest.main()
