#!/usr/bin/env python3
"""Zero-token usage checker and leftover-window decision engine for /sci:leftover."""

from __future__ import annotations

import argparse
import json
import os
import platform
import subprocess
import urllib.error
import urllib.request
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

DEFAULT_CONFIG_PATH = Path.home() / ".config" / "sci-leftover" / "config.json"
DEFAULT_CACHE_PATH = Path.home() / ".cache" / "sci-leftover" / "usage.json"
DEFAULT_STATE_PATH = Path.home() / ".local" / "share" / "sci-leftover" / "state.json"
OAUTH_USAGE_URL = "https://api.anthropic.com/api/oauth/usage"


def expand_path(raw: str | Path) -> Path:
    return Path(os.path.expanduser(str(raw))).resolve()


def parse_timestamp(value: Any) -> datetime | None:
    if value is None:
        return None
    if isinstance(value, (int, float)):
        ts = float(value)
        if ts > 1e12:
            ts /= 1000.0
        return datetime.fromtimestamp(ts, tz=UTC)
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        if text.endswith("Z"):
            text = text[:-1] + "+00:00"
        try:
            dt = datetime.fromisoformat(text)
        except ValueError:
            return None
        return dt if dt.tzinfo else dt.replace(tzinfo=UTC)
    return None


def load_config(config_path: Path | None = None) -> dict[str, Any]:
    path = config_path or expand_path(os.environ.get("SCI_LEFTOVER_CONFIG", DEFAULT_CONFIG_PATH))
    if not path.exists():
        raise FileNotFoundError(f"Config file not found: {path}")
    with path.open("r", encoding="utf-8") as f:
        return json.load(f)


def normalize_window(raw: Any) -> dict[str, Any] | None:
    if not isinstance(raw, dict):
        return None
    used = raw.get("used_percentage")
    if used is None:
        used = raw.get("utilization")
    resets = raw.get("resets_at") or raw.get("reset_at")
    if used is None or resets is None:
        return None
    try:
        used_pct = float(used)
    except (TypeError, ValueError):
        return None
    resets_dt = parse_timestamp(resets)
    if resets_dt is None:
        return None
    return {
        "used_percentage": used_pct,
        "resets_at": resets_dt.isoformat().replace("+00:00", "Z"),
    }


def read_status_cache(
    cache_path: Path, max_age_minutes: float, now: datetime
) -> dict[str, Any] | None:
    if not cache_path.exists():
        return None
    try:
        with cache_path.open("r", encoding="utf-8") as f:
            data = json.load(f)
    except Exception:
        return None
    updated = parse_timestamp(data.get("updated_at"))
    if updated is None:
        updated = datetime.fromtimestamp(cache_path.stat().st_mtime, tz=UTC)
    age_minutes = (now - updated).total_seconds() / 60.0
    if age_minutes > max_age_minutes:
        return None
    five = normalize_window(data.get("five_hour"))
    seven = normalize_window(data.get("seven_day"))
    if five is None and seven is None:
        return None
    return {
        "source": "status_cache",
        "updated_at": updated.isoformat().replace("+00:00", "Z"),
        "age_minutes": round(age_minutes, 1),
        "five_hour": five,
        "seven_day": seven,
    }


def read_custom_command(command: str) -> dict[str, Any] | None:
    try:
        proc = subprocess.run(
            command,
            shell=True,
            check=True,
            capture_output=True,
            text=True,
            timeout=15,
        )
        data = json.loads(proc.stdout)
    except Exception:
        return None
    five = normalize_window(data.get("five_hour"))
    seven = normalize_window(data.get("seven_day"))
    if five is None and seven is None:
        return None
    return {
        "source": "command",
        "updated_at": datetime.now(UTC).isoformat().replace("+00:00", "Z"),
        "five_hour": five,
        "seven_day": seven,
    }


def _read_claude_oauth_token() -> str | None:
    creds_path = Path.home() / ".claude" / ".credentials.json"
    if creds_path.exists():
        try:
            with creds_path.open("r", encoding="utf-8") as f:
                creds = json.load(f)
            token = (creds.get("claudeAiOauth") or {}).get("accessToken")
            if isinstance(token, str) and token:
                return token
        except Exception:
            pass
    if platform.system() == "Darwin":
        try:
            proc = subprocess.run(
                ["security", "find-generic-password", "-s", "Claude Code-credentials", "-w"],
                capture_output=True,
                text=True,
                timeout=5,
                check=False,
            )
            if proc.returncode == 0 and proc.stdout.strip():
                creds = json.loads(proc.stdout.strip())
                token = (creds.get("claudeAiOauth") or {}).get("accessToken")
                if isinstance(token, str) and token:
                    return token
        except Exception:
            pass
    return None


def fetch_oauth_usage() -> dict[str, Any] | None:
    token = _read_claude_oauth_token()
    if not token:
        return None
    req = urllib.request.Request(
        OAUTH_USAGE_URL,
        headers={
            "Authorization": f"Bearer {token}",
            "anthropic-beta": "oauth-2025-04-20",
            "Accept": "application/json",
            "User-Agent": "sci-leftover/0.1",
        },
        method="GET",
    )
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            data = json.loads(resp.read().decode("utf-8"))
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, OSError):
        return None
    five = normalize_window(data.get("five_hour"))
    seven = normalize_window(data.get("seven_day"))
    if five is None and seven is None:
        return None
    return {
        "source": "oauth",
        "updated_at": datetime.now(UTC).isoformat().replace("+00:00", "Z"),
        "five_hour": five,
        "seven_day": seven,
    }


def get_usage(config: dict[str, Any], now: datetime) -> dict[str, Any] | None:
    usage_cfg = config.get("usage") or {}
    source = str(usage_cfg.get("source") or "auto")
    cache_path = expand_path(usage_cfg.get("status_cache_path") or DEFAULT_CACHE_PATH)
    max_age = float(usage_cfg.get("max_cache_age_minutes", 180))
    custom_cmd = usage_cfg.get("custom_command")

    if source == "command":
        return read_custom_command(custom_cmd) if custom_cmd else None
    if source == "status_cache":
        return read_status_cache(cache_path, max_age, now)
    if source == "oauth":
        return fetch_oauth_usage()

    if custom_cmd:
        result = read_custom_command(custom_cmd)
        if result:
            return result
    cached = read_status_cache(cache_path, max_age, now)
    if cached:
        return cached
    return fetch_oauth_usage()


def minutes_since_claude_activity(now: datetime, projects_dir: Path | None = None) -> float | None:
    root = projects_dir or (Path.home() / ".claude" / "projects")
    if not root.exists():
        return None
    latest_mtime: float | None = None
    try:
        for dirpath, _dirnames, filenames in os.walk(root):
            for name in filenames:
                if not name.endswith(".jsonl"):
                    continue
                try:
                    mtime = os.path.getmtime(os.path.join(dirpath, name))
                except OSError:
                    continue
                if latest_mtime is None or mtime > latest_mtime:
                    latest_mtime = mtime
    except OSError:
        return None
    if latest_mtime is None:
        return None
    return max(0.0, (now.timestamp() - latest_mtime) / 60.0)


def load_state(state_path: Path | None = None) -> dict[str, Any]:
    path = state_path or DEFAULT_STATE_PATH
    if not path.exists():
        return {}
    try:
        with path.open("r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def evaluate(
    config: dict[str, Any],
    usage: dict[str, Any] | None,
    *,
    now: datetime | None = None,
    idle_minutes: float | None = None,
    state: dict[str, Any] | None = None,
) -> dict[str, Any]:
    now = now or datetime.now(UTC)
    state = state or {}
    runner = config.get("runner") or {}

    if not config.get("enabled", True):
        return {"should_run": False, "reason": "disabled_in_config", "usage": usage}

    enabled_targets = [t for t in (config.get("targets") or []) if t.get("enabled", True)]
    if not enabled_targets:
        return {"should_run": False, "reason": "no_enabled_targets", "usage": usage}

    cooldown_minutes = float(runner.get("cooldown_minutes", 45))
    last_run_dt = parse_timestamp(state.get("last_run_at"))
    if last_run_dt is not None and cooldown_minutes > 0:
        since_last = (now - last_run_dt).total_seconds() / 60.0
        if since_last < cooldown_minutes:
            return {
                "should_run": False,
                "reason": "cooldown_active",
                "minutes_since_last_run": round(since_last, 1),
                "cooldown_minutes": cooldown_minutes,
                "usage": usage,
            }

    min_idle = float(runner.get("min_idle_minutes", 15))
    if idle_minutes is not None and min_idle > 0 and idle_minutes < min_idle:
        return {
            "should_run": False,
            "reason": "user_recently_active",
            "idle_minutes": round(idle_minutes, 1),
            "min_idle_minutes": min_idle,
            "usage": usage,
        }

    if not usage:
        return {
            "should_run": False,
            "reason": "usage_unavailable",
            "hint": (
                "Install the statusLine hook (`leftover_schedule.py install-statusline`) "
                "or configure usage.custom_command."
            ),
            "usage": None,
        }

    windows_cfg = (config.get("usage") or {}).get("windows") or {}
    evaluations: list[dict[str, Any]] = []
    best_match: dict[str, Any] | None = None

    for key in ("five_hour", "seven_day"):
        w_cfg = windows_cfg.get(key) or {}
        if not w_cfg.get("enabled", False):
            continue
        w_data = usage.get(key)
        if not isinstance(w_data, dict):
            evaluations.append({"window": key, "status": "missing"})
            continue
        used_pct = float(w_data["used_percentage"])
        resets_dt = parse_timestamp(w_data["resets_at"])
        if resets_dt is None:
            evaluations.append({"window": key, "status": "invalid_reset"})
            continue
        minutes_left = (resets_dt - now).total_seconds() / 60.0
        trigger_within = float(w_cfg.get("trigger_within_minutes", 90))
        max_used = float(w_cfg.get("max_used_percent", 75))
        stop_at = float(w_cfg.get("stop_at_percent", 92))
        budget_remaining = max(0.0, round(stop_at - used_pct, 1))

        entry: dict[str, Any] = {
            "window": key,
            "used_percent": round(used_pct, 1),
            "minutes_until_reset": round(minutes_left, 1),
            "trigger_within_minutes": trigger_within,
            "max_used_percent": max_used,
            "stop_at_percent": stop_at,
            "budget_remaining_percent": budget_remaining,
        }
        if minutes_left <= 0:
            entry["status"] = "reset_passed"
        elif minutes_left > trigger_within:
            entry["status"] = "outside_trigger_window"
        elif used_pct > max_used:
            entry["status"] = "usage_above_threshold"
        elif budget_remaining <= 0:
            entry["status"] = "no_budget_headroom"
        else:
            entry["status"] = "ready"
            if best_match is None or minutes_left < best_match["minutes_until_reset"]:
                best_match = entry
        evaluations.append(entry)

    if best_match is not None:
        return {
            "should_run": True,
            "reason": "leftover_window_open",
            "window": best_match["window"],
            "used_percent": best_match["used_percent"],
            "minutes_until_reset": best_match["minutes_until_reset"],
            "budget_remaining_percent": best_match["budget_remaining_percent"],
            "windows": evaluations,
            "usage_source": usage.get("source"),
        }

    return {
        "should_run": False,
        "reason": "no_window_ready",
        "windows": evaluations,
        "usage_source": usage.get("source"),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Check leftover Claude Code usage against reset thresholds."
    )
    parser.add_argument("--config", type=Path, default=None, help="Path to config.json")
    parser.add_argument("--state", type=Path, default=None, help="Path to state.json")
    parser.add_argument("--pretty", action="store_true", help="Pretty-print JSON output")
    args = parser.parse_args(argv)

    try:
        config = load_config(args.config)
    except FileNotFoundError as exc:
        print(json.dumps({"should_run": False, "reason": "config_missing", "error": str(exc)}))
        return 1

    now = datetime.now(UTC)
    usage = get_usage(config, now)
    idle = minutes_since_claude_activity(now)
    state = load_state(args.state)
    result = evaluate(config, usage, now=now, idle_minutes=idle, state=state)
    print(json.dumps(result, indent=2 if args.pretty else None))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
