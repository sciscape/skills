#!/usr/bin/env bash
# Claude Code statusLine hook that caches rate_limits locally for zero-token polling.
# Reads Claude Code's status JSON from stdin, writes ~/.cache/sci-leftover/usage.json,
# and prints a compact status line.
set -euo pipefail

cache_path="${SCI_LEFTOVER_USAGE_CACHE:-$HOME/.cache/sci-leftover/usage.json}"
mkdir -p "$(dirname "$cache_path")"

input="$(cat)"
if [[ -z "$input" ]]; then
  exit 0
fi

printf '%s' "$input" | python3 -c '
import json, os, sys, tempfile
from datetime import datetime, timezone

cache_path = sys.argv[1]
raw = sys.stdin.read()
try:
    data = json.loads(raw)
except Exception:
    sys.exit(0)

rl = data.get("rate_limits") or {}
five = rl.get("five_hour")
week = rl.get("seven_day")

if isinstance(five, dict) or isinstance(week, dict):
    payload = {
        "updated_at": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
        "source": "status_cache",
        "five_hour": five if isinstance(five, dict) else None,
        "seven_day": week if isinstance(week, dict) else None,
    }
    parent = os.path.dirname(cache_path)
    fd, tmp = tempfile.mkstemp(dir=parent, prefix=".usage-", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(payload, f, indent=2)
        os.replace(tmp, cache_path)
    except Exception:
        try:
            os.unlink(tmp)
        except OSError:
            pass

parts = []
if isinstance(five, dict) and five.get("used_percentage") is not None:
    pct = round(float(five["used_percentage"]))
    parts.append(f"5h {pct}%")
if isinstance(week, dict) and week.get("used_percentage") is not None:
    pct = round(float(week["used_percentage"]))
    parts.append(f"7d {pct}%")
if parts:
    print(" · ".join(parts))
' "$cache_path"
