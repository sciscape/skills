"""Unit tests for /sci:leftover usage checking, prompt building, and statusLine hook."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from unittest import mock

REPO = Path(__file__).resolve().parents[1]
SCRIPTS = REPO / "plugins" / "sci" / "scripts"
sys.path.insert(0, str(SCRIPTS))

import leftover_dispatch  # noqa: E402
import leftover_usage  # noqa: E402


def _base_config() -> dict[str, Any]:
    return {
        "version": 1,
        "enabled": True,
        "sciscape": {
            "origin": "https://sciscape.io",
            "publish": {
                "mode": "auto",
                "account": "github alice",
                "archive": "https://github.com/alice/sci-archive",
                "fallback_to_draft": True,
            },
        },
        "usage": {
            "source": "status_cache",
            "windows": {
                "five_hour": {
                    "enabled": True,
                    "trigger_within_minutes": 90,
                    "max_used_percent": 75,
                    "stop_at_percent": 92,
                },
                "seven_day": {
                    "enabled": True,
                    "trigger_within_minutes": 720,
                    "max_used_percent": 85,
                    "stop_at_percent": 95,
                },
            },
        },
        "runner": {
            "command": "claude",
            "permission_mode": "bypassPermissions",
            "max_turns": 40,
            "min_idle_minutes": 15,
            "cooldown_minutes": 45,
        },
        "selection": {"strategy": "round_robin", "rotate_after_run": True},
        "targets": [
            {
                "id": "camp-1",
                "type": "campaign",
                "enabled": True,
                "campaign_id": "a" * 64,
                "title": "Test campaign",
            },
            {
                "id": "custom-1",
                "type": "custom",
                "enabled": True,
                "prompt": "Run benchmarks",
            },
        ],
    }


def test_triggers_inside_five_hour_window() -> None:
    now = datetime(2026, 12, 25, 12, 0, tzinfo=UTC)
    usage = {
        "source": "status_cache",
        "five_hour": {
            "used_percentage": 40.0,
            "resets_at": (now + timedelta(minutes=60)).isoformat(),
        },
        "seven_day": {
            "used_percentage": 50.0,
            "resets_at": (now + timedelta(days=3)).isoformat(),
        },
    }
    decision = leftover_usage.evaluate(_base_config(), usage, now=now, idle_minutes=30, state={})
    assert decision["should_run"] is True
    assert decision["window"] == "five_hour"
    assert decision["budget_remaining_percent"] == 52.0


def test_skips_when_outside_window() -> None:
    now = datetime(2026, 12, 25, 12, 0, tzinfo=UTC)
    usage = {
        "source": "status_cache",
        "five_hour": {
            "used_percentage": 20.0,
            "resets_at": (now + timedelta(minutes=240)).isoformat(),
        },
        "seven_day": {
            "used_percentage": 30.0,
            "resets_at": (now + timedelta(days=4)).isoformat(),
        },
    }
    decision = leftover_usage.evaluate(_base_config(), usage, now=now, idle_minutes=30, state={})
    assert decision["should_run"] is False
    assert decision["reason"] == "no_window_ready"


def test_skips_when_usage_already_high() -> None:
    now = datetime(2026, 12, 25, 12, 0, tzinfo=UTC)
    usage = {
        "source": "status_cache",
        "five_hour": {
            "used_percentage": 80.0,
            "resets_at": (now + timedelta(minutes=30)).isoformat(),
        },
    }
    decision = leftover_usage.evaluate(_base_config(), usage, now=now, idle_minutes=30, state={})
    assert decision["should_run"] is False


def test_skips_when_user_active_or_in_cooldown() -> None:
    now = datetime(2026, 12, 25, 12, 0, tzinfo=UTC)
    usage = {
        "source": "status_cache",
        "five_hour": {
            "used_percentage": 30.0,
            "resets_at": (now + timedelta(minutes=30)).isoformat(),
        },
    }
    d_active = leftover_usage.evaluate(_base_config(), usage, now=now, idle_minutes=5, state={})
    assert d_active["should_run"] is False
    assert d_active["reason"] == "user_recently_active"

    recent = (now - timedelta(minutes=10)).isoformat()
    d_cool = leftover_usage.evaluate(
        _base_config(), usage, now=now, idle_minutes=30, state={"last_run_at": recent}
    )
    assert d_cool["should_run"] is False
    assert d_cool["reason"] == "cooldown_active"


def test_auto_publish_prompt_when_ready() -> None:
    cfg = _base_config()
    target = cfg["targets"][0]
    decision = {
        "window": "five_hour",
        "used_percent": 40.0,
        "minutes_until_reset": 60.0,
        "budget_remaining_percent": 52.0,
    }
    with mock.patch.object(leftover_dispatch, "_sci_publish_ready", return_value=(True, [])):
        prompt, cwd = leftover_dispatch.build_prompt(cfg, target, decision, fetch_live=False)
    assert cwd is None
    assert f"sci:sha256:{'a' * 64}" in prompt
    assert "sci publish" in prompt
    assert "--account github alice" in prompt


def test_falls_back_to_draft_when_creds_missing() -> None:
    cfg = _base_config()
    target = cfg["targets"][0]
    with mock.patch.object(
        leftover_dispatch, "_sci_publish_ready", return_value=(False, ["signing key missing"])
    ):
        prompt, _ = leftover_dispatch.build_prompt(cfg, target, {}, fetch_live=False)
    assert "Draft-only" in prompt
    assert "signing key missing" in prompt


def test_round_robin_target_selection() -> None:
    cfg = _base_config()
    t0, idx0 = leftover_dispatch.select_target(cfg, {"next_target_index": 0})
    t1, idx1 = leftover_dispatch.select_target(cfg, {"next_target_index": 1})
    assert (t0["id"], idx0) == ("camp-1", 0)
    assert (t1["id"], idx1) == ("custom-1", 1)


def test_record_usage_hook_writes_cache(tmp_path: Path) -> None:
    hook = SCRIPTS / "leftover_record_usage.sh"
    cache = tmp_path / "usage.json"
    payload = {
        "rate_limits": {
            "five_hour": {"used_percentage": 37.4, "resets_at": "2026-12-25T17:00:00Z"},
            "seven_day": {"used_percentage": 52.1, "resets_at": "2026-12-30T00:00:00Z"},
        }
    }
    env = {**os.environ, "SCI_LEFTOVER_USAGE_CACHE": str(cache)}
    proc = subprocess.run(
        ["bash", str(hook)],
        input=json.dumps(payload),
        text=True,
        capture_output=True,
        env=env,
        check=True,
    )
    assert "5h 37%" in proc.stdout
    assert "7d 52%" in proc.stdout
    saved = json.loads(cache.read_text(encoding="utf-8"))
    assert saved["five_hour"]["used_percentage"] == 37.4
