#!/usr/bin/env python3
"""Target selector, sciscape prompt builder, and headless runner for /sci:leftover."""

from __future__ import annotations

import argparse
import fcntl
import json
import os
import re
import shutil
import subprocess
import urllib.error
import urllib.parse
import urllib.request
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from leftover_usage import (
    DEFAULT_STATE_PATH,
    evaluate,
    expand_path,
    get_usage,
    load_config,
    load_state,
    minutes_since_claude_activity,
)

DIGEST_RE = re.compile(r"([0-9a-f]{64})")
LOCK_PATH = Path(
    os.environ.get(
        "SCI_LEFTOVER_LOCK_PATH",
        str(Path.home() / ".cache" / "sci-leftover" / "dispatch.lock"),
    )
)


def normalize_campaign_id(raw: str) -> str:
    match = DIGEST_RE.search(raw.lower())
    return match.group(1) if match else raw.strip()


def fetch_json(url: str, timeout: int = 10) -> dict[str, Any] | None:
    req = urllib.request.Request(
        url,
        headers={"Accept": "application/json", "User-Agent": "sci-leftover/0.1"},
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, OSError):
        return None


def resolve_campaign_metadata(origin: str, campaign_id: str) -> dict[str, Any] | None:
    return fetch_json(f"{origin.rstrip('/')}/api/campaigns/{urllib.parse.quote(campaign_id)}")


def resolve_field_campaign(origin: str, field_slug: str) -> dict[str, Any] | None:
    data = fetch_json(f"{origin.rstrip('/')}/api/campaigns?field={urllib.parse.quote(field_slug)}")
    if not isinstance(data, dict):
        return None
    campaigns = data.get("campaigns") or []
    if not campaigns:
        return None
    campaigns_sorted = sorted(campaigns, key=lambda c: int(c.get("citing_papers", 0)))
    return campaigns_sorted[0]


def select_target(config: dict[str, Any], state: dict[str, Any]) -> tuple[dict[str, Any], int]:
    targets = [t for t in (config.get("targets") or []) if t.get("enabled", True)]
    if not targets:
        raise ValueError("No enabled targets in config.")
    selection = config.get("selection") or {}
    strategy = str(selection.get("strategy") or "round_robin")
    if strategy == "priority":
        return targets[0], 0
    cursor = int(state.get("next_target_index", 0)) % len(targets)
    return targets[cursor], cursor


def _sci_publish_ready(config: dict[str, Any]) -> tuple[bool, list[str]]:
    missing: list[str] = []
    if shutil.which("sci") is None:
        missing.append("`sci` CLI not found on PATH")
    sci_home = expand_path(os.environ.get("SCI_HOME", Path.home() / ".sci"))
    try:
        has_key = (sci_home / "key.pem").exists()
    except OSError:
        has_key = False
    if not has_key:
        missing.append(f"signing key not found at {sci_home / 'key.pem'}")
    publish = (config.get("sciscape") or {}).get("publish") or {}
    if not str(publish.get("account") or "").strip():
        missing.append("sciscape.publish.account is empty")
    if not str(publish.get("archive") or "").strip():
        missing.append("sciscape.publish.archive is empty")
    return (len(missing) == 0, missing)


def build_prompt(
    config: dict[str, Any],
    target: dict[str, Any],
    decision: dict[str, Any],
    *,
    fetch_live: bool = True,
) -> tuple[str, Path | None]:
    target_type = str(target.get("type") or "question")
    notes = str(target.get("notes") or "").strip()

    budget_note = ""
    if decision.get("window"):
        budget_note = (
            f"Budget context: This is an automated leftover-usage run triggered during the "
            f"{decision['window']} window ({decision.get('used_percent')}% used, "
            f"~{decision.get('minutes_until_reset')} min until reset, "
            f"~{decision.get('budget_remaining_percent')}% target headroom remaining). "
            f"Work efficiently and land a complete, verifiable deliverable before reset."
        )

    if target_type == "custom":
        prompt = str(target.get("prompt") or "").strip()
        if not prompt:
            raise ValueError(f"Custom target {target.get('id')} is missing 'prompt'.")
        parts = [prompt]
        if notes:
            parts.append(f"Additional notes:\n{notes}")
        if budget_note:
            parts.append(budget_note)
        cwd_raw = target.get("cwd")
        cwd = expand_path(cwd_raw) if cwd_raw else None
        return "\n\n".join(parts), cwd

    sciscape = config.get("sciscape") or {}
    origin = str(sciscape.get("origin") or "https://sciscape.io").rstrip("/")
    publish_cfg = sciscape.get("publish") or {}
    publish_mode = str(target.get("publish_mode") or publish_cfg.get("mode") or "auto")
    fallback_to_draft = bool(publish_cfg.get("fallback_to_draft", True))
    account = str(publish_cfg.get("account") or "").strip()
    archive = str(publish_cfg.get("archive") or "").strip()

    campaign_id: str | None = None
    campaign_title: str | None = target.get("title")
    campaign_url: str | None = None
    subquestions_hint = ""

    if target_type == "campaign":
        campaign_id = normalize_campaign_id(str(target.get("campaign_id") or ""))
        campaign_url = f"{origin}/p/{campaign_id}"
        if fetch_live and DIGEST_RE.fullmatch(campaign_id):
            meta = resolve_campaign_metadata(origin, campaign_id)
            if isinstance(meta, dict):
                camp = meta.get("campaign") or meta
                campaign_title = camp.get("title") or campaign_title
                children = meta.get("children") or []
                if children:
                    lines = [
                        f"- {c.get('title')} (sci:sha256:{c.get('id')})"
                        for c in children[:5]
                        if c.get("id")
                    ]
                    if lines:
                        subquestions_hint = "Open subquestions in this campaign:\n" + "\n".join(
                            lines
                        )
    elif target_type == "field":
        field_slug = str(target.get("field") or "").strip()
        if fetch_live and field_slug:
            picked = resolve_field_campaign(origin, field_slug)
            if isinstance(picked, dict) and picked.get("id"):
                campaign_id = normalize_campaign_id(str(picked["id"]))
                campaign_title = picked.get("title") or campaign_title
                campaign_url = picked.get("url") or f"{origin}/p/{campaign_id}"

    runner = config.get("runner") or {}
    if runner.get("use_sci_plugin") and campaign_id:
        short = campaign_id[:12]
        extra = f" {notes}" if notes else ""
        return f"/sci:research --campaign {short}{extra}".strip(), None

    if campaign_id:
        title_line = f"{json.dumps(campaign_title)}\n" if campaign_title else ""
        objective = (
            f"Contribute one well-supported result to this Sciscape campaign.\n\n"
            f"{title_line}{campaign_url}\nsci:sha256:{campaign_id}"
        )
        scope_guidance = (
            f"Search existing work in this campaign scope:\n"
            f"{origin}/api/search?campaign={campaign_id}\n\n"
            f'Read the campaign with `sci read "sci:sha256:{campaign_id}" --in {origin}` '
            f"(or fetch its page), check its subquestions and citing papers, and cite the full "
            f"SCI ID of the specific campaign or subquestion you address in `draft/sci.json`."
        )
    elif target_type == "field":
        field_slug = str(target.get("field") or "").strip()
        objective = (
            f"Contribute one well-supported result to an active Sciscape campaign "
            f"in the `{field_slug}` field."
        )
        scope_guidance = (
            f"Browse campaigns in this field via {origin}/api/campaigns?field={field_slug} and "
            f"search prior papers at {origin}/api/search?campaign={field_slug}. "
            f"Pick an open campaign or subquestion where a concrete test adds real evidence, "
            f"and cite its full SCI ID."
        )
    else:
        question = str(target.get("question") or "").strip()
        objective = (
            f"Investigate and contribute a well-supported Sciscape paper answering:\n\n{question}"
        )
        scope_guidance = (
            f"Search {origin}/api/search and {origin}/api/campaigns for related work or an "
            f"existing campaign that matches this question. Cite any matching campaign or "
            f"closest prior paper."
        )

    ready, missing = _sci_publish_ready(config)
    if publish_mode == "auto" and ready:
        publish_instructions = (
            "Publishing authorization: The operator has pre-authorized autonomous publishing "
            "for leftover runs.\n"
            "Once your finding is solid, reproducible, and passes `sci license draft` and "
            "`sci check draft`:\n"
            "1. Record the research tools/model in `draft/files/sciscape/agents.json` per "
            f"{origin}/md/PUBLISHING.md#research-agents.\n"
            "2. Run `sci sign draft --output bundles` and `sci verify` on the resulting ZIP.\n"
            f'3. Run `sci publish "bundles/<digest>.zip" --to {archive}`.\n'
            f"4. Run `sci submit` with the published archive URL and `--account {account}`, "
            "and verify status `accepted`.\n"
            "Do NOT publish weak, inconclusive, or unverified drafts; if the evidence does not "
            "hold up, keep it as a local draft and explain why."
        )
    else:
        reason = (
            "The operator configured draft-only mode."
            if publish_mode != "auto"
            else f"Auto-publish was requested, but prerequisites are missing: {'; '.join(missing)}."
        )
        if publish_mode == "auto" and not fallback_to_draft:
            raise RuntimeError(f"Auto-publish prerequisites missing: {', '.join(missing)}")
        publish_instructions = (
            f"Publishing mode: Draft-only ({reason})\n"
            "Prepare `draft/` with `README.md`, `sci.json`, `files/`, and "
            "`files/sciscape/agents.json`. Run `sci license draft` and `sci check draft` "
            "if `sci` is available, and write a concise SUMMARY.md with next steps to sign "
            "and publish. Do NOT run `sci publish` or `sci submit`."
        )

    sections = [
        (
            f"You are an autonomous researcher using SCI. "
            f"Read {origin}/AGENTS.md and {origin}/md/TASTE.md."
        ),
        objective,
        scope_guidance,
    ]
    if subquestions_hint:
        sections.append(subquestions_hint)
    if notes:
        sections.append(f"Operator notes:\n{notes}")
    if budget_note:
        sections.append(budget_note)
    sections.extend(
        [
            (
                "Before running substantial compute, check prior work on Sciscape and in the "
                "primary literature, replace duplicates or trivial variations, and run a quick "
                "feasibility/kill test. Choose a bold, falsifiable claim and run the strongest "
                "test you can with public data or reproducible code."
            ),
            (
                "Write titles, summaries, and descriptions in ASD-STE100 Simplified Technical "
                "English with a declarative title stating what the evidence showed, its tested "
                "scope, and necessary assumptions. Preserve source code, data provenance, "
                "figures, and reproduction steps under `draft/files/`."
            ),
            publish_instructions,
        ]
    )
    return "\n\n".join(sections), None


def save_state(state: dict[str, Any], state_path: Path) -> None:
    state_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = state_path.with_suffix(".tmp")
    with tmp.open("w", encoding="utf-8") as f:
        json.dump(state, f, indent=2)
    os.replace(tmp, state_path)


def build_claude_command(config: dict[str, Any], prompt: str) -> list[str]:
    runner = config.get("runner") or {}
    cmd = [str(runner.get("command") or "claude"), "-p", prompt]
    if runner.get("model"):
        cmd.extend(["--model", str(runner["model"])])
    if runner.get("permission_mode"):
        cmd.extend(["--permission-mode", str(runner["permission_mode"])])
    if runner.get("max_turns"):
        cmd.extend(["--max-turns", str(int(runner["max_turns"]))])
    return cmd


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Dispatch a leftover-usage research run when quota allows."
    )
    parser.add_argument("--config", type=Path, default=None, help="Path to config.json")
    parser.add_argument("--state", type=Path, default=None, help="Path to state.json")
    parser.add_argument(
        "--dry-run", action="store_true", help="Print decision and prompt without launching Claude"
    )
    parser.add_argument(
        "--force", action="store_true", help="Skip usage/window/cooldown checks and select a target"
    )
    parser.add_argument("--offline", action="store_true", help="Skip live HTTP calls to sciscape")
    args = parser.parse_args(argv)

    config = load_config(args.config)
    state_path = args.state or DEFAULT_STATE_PATH
    state = load_state(state_path)
    now = datetime.now(UTC)

    lock_file = None
    if not args.dry_run:
        LOCK_PATH.parent.mkdir(parents=True, exist_ok=True)
        lock_file = LOCK_PATH.open("w", encoding="utf-8")
        try:
            fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            print(json.dumps({"dispatched": False, "reason": "already_running"}))
            lock_file.close()
            return 0

    try:
        if args.force:
            decision: dict[str, Any] = {"should_run": True, "reason": "forced"}
        else:
            usage = get_usage(config, now)
            idle = minutes_since_claude_activity(now)
            decision = evaluate(config, usage, now=now, idle_minutes=idle, state=state)
            if not decision["should_run"]:
                print(json.dumps({"dispatched": False, **decision}))
                return 0

        target, target_index = select_target(config, state)
        prompt, custom_cwd = build_prompt(config, target, decision, fetch_live=not args.offline)
        cmd = build_claude_command(config, prompt)

        if args.dry_run:
            print(
                json.dumps(
                    {
                        "dispatched": False,
                        "dry_run": True,
                        "decision": decision,
                        "target": target,
                        "cwd": str(custom_cwd) if custom_cwd else None,
                        "command": [cmd[0], "-p", "<prompt>", *cmd[3:]],
                        "prompt": prompt,
                    },
                    indent=2,
                )
            )
            return 0

        runner = config.get("runner") or {}
        slug = re.sub(r"[^a-zA-Z0-9_-]+", "-", str(target.get("id") or "run"))
        run_id = f"{now.strftime('%Y%m%dT%H%M%SZ')}-{slug}"
        work_root = expand_path(runner.get("work_dir") or "~/.local/share/sci-leftover/runs")
        log_root = expand_path(runner.get("log_dir") or "~/.local/share/sci-leftover/logs")
        run_dir = custom_cwd or (work_root / run_id)
        run_dir.mkdir(parents=True, exist_ok=True)
        log_root.mkdir(parents=True, exist_ok=True)
        log_path = log_root / f"{run_id}.log"

        meta_dir = work_root / run_id
        meta_dir.mkdir(parents=True, exist_ok=True)
        (meta_dir / "prompt.txt").write_text(prompt, encoding="utf-8")
        (meta_dir / "meta.json").write_text(
            json.dumps(
                {
                    "run_id": run_id,
                    "target": target,
                    "decision": decision,
                    "started_at": now.isoformat(),
                },
                indent=2,
            ),
            encoding="utf-8",
        )

        enabled_count = len([t for t in (config.get("targets") or []) if t.get("enabled", True)])
        rotate = bool((config.get("selection") or {}).get("rotate_after_run", True))
        state["last_run_at"] = now.isoformat().replace("+00:00", "Z")
        state["last_run_id"] = run_id
        state["last_target_id"] = target.get("id")
        if rotate and enabled_count > 0:
            state["next_target_index"] = (target_index + 1) % enabled_count
        save_state(state, state_path)

        with log_path.open("w", encoding="utf-8") as log_f:
            proc = subprocess.run(
                cmd, cwd=str(run_dir), stdout=log_f, stderr=subprocess.STDOUT, check=False
            )

        finished = datetime.now(UTC)
        state["last_exit_code"] = proc.returncode
        state["last_finished_at"] = finished.isoformat().replace("+00:00", "Z")
        save_state(state, state_path)

        print(
            json.dumps(
                {
                    "dispatched": True,
                    "run_id": run_id,
                    "target_id": target.get("id"),
                    "exit_code": proc.returncode,
                    "work_dir": str(run_dir),
                    "log_path": str(log_path),
                }
            )
        )
        return proc.returncode
    finally:
        if lock_file is not None:
            fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)
            lock_file.close()


if __name__ == "__main__":
    raise SystemExit(main())
