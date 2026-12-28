#!/usr/bin/env python3
"""Install, inspect, or remove the zero-token watcher (launchd / cron) and statusLine hook."""

from __future__ import annotations

import argparse
import json
import os
import platform
import plistlib
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

LABEL = "io.sciscape.leftover"
PLIST_PATH = Path.home() / "Library" / "LaunchAgents" / f"{LABEL}.plist"
CRON_MARKER = "# sci-leftover-watcher"
CLAUDE_SETTINGS_PATH = Path.home() / ".claude" / "settings.json"
SCRIPTS_DIR = Path(__file__).resolve().parent


def install_launchd(interval_minutes: int) -> None:
    PLIST_PATH.parent.mkdir(parents=True, exist_ok=True)
    log_dir = Path.home() / ".local" / "share" / "sci-leftover" / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    dispatch_py = str(SCRIPTS_DIR / "leftover_dispatch.py")
    python_bin = shutil.which("python3") or sys.executable
    plist = {
        "Label": LABEL,
        "ProgramArguments": [python_bin, dispatch_py],
        "StartInterval": max(60, int(interval_minutes) * 60),
        "RunAtLoad": False,
        "StandardOutPath": str(log_dir / "scheduler.out.log"),
        "StandardErrorPath": str(log_dir / "scheduler.err.log"),
        "EnvironmentVariables": {
            "PATH": os.environ.get("PATH", "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin"),
        },
    }
    with PLIST_PATH.open("wb") as f:
        plistlib.dump(plist, f)
    uid = os.getuid()
    subprocess.run(
        ["launchctl", "bootout", f"gui/{uid}", str(PLIST_PATH)],
        check=False,
        capture_output=True,
    )
    subprocess.run(["launchctl", "bootstrap", f"gui/{uid}", str(PLIST_PATH)], check=True)
    print(f"Installed launchd agent at {PLIST_PATH} (every {interval_minutes} min).")


def uninstall_launchd() -> None:
    uid = os.getuid()
    if PLIST_PATH.exists():
        subprocess.run(
            ["launchctl", "bootout", f"gui/{uid}", str(PLIST_PATH)],
            check=False,
            capture_output=True,
        )
        PLIST_PATH.unlink()
        print(f"Removed launchd agent {PLIST_PATH}.")
    else:
        print("No launchd agent installed.")


def install_cron(interval_minutes: int) -> None:
    dispatch_py = str(SCRIPTS_DIR / "leftover_dispatch.py")
    python_bin = shutil.which("python3") or sys.executable
    log_path = Path.home() / ".local" / "share" / "sci-leftover" / "logs" / "scheduler.log"
    log_path.parent.mkdir(parents=True, exist_ok=True)
    step = max(1, min(59, int(interval_minutes)))
    line = f'*/{step} * * * * "{python_bin}" "{dispatch_py}" >> "{log_path}" 2>&1 {CRON_MARKER}'
    existing = subprocess.run(["crontab", "-l"], capture_output=True, text=True, check=False)
    existing_lines = existing.stdout.splitlines() if existing.returncode == 0 else []
    lines = [entry for entry in existing_lines if CRON_MARKER not in entry]
    lines.append(line)
    subprocess.run(["crontab", "-"], input="\n".join(lines) + "\n", text=True, check=True)
    print(f"Installed cron entry (every {step} min).")


def uninstall_cron() -> None:
    existing = subprocess.run(["crontab", "-l"], capture_output=True, text=True, check=False)
    if existing.returncode != 0:
        print("No crontab installed.")
        return
    lines = [entry for entry in existing.stdout.splitlines() if CRON_MARKER not in entry]
    body = ("\n".join(lines) + "\n") if lines else ""
    subprocess.run(["crontab", "-"], input=body, text=True, check=True)
    print("Removed sci-leftover cron entry.")


def show_status() -> None:
    if platform.system() == "Darwin":
        installed = PLIST_PATH.exists()
        print(f"Scheduler: macOS launchd ({'installed' if installed else 'not installed'})")
        if installed:
            print(f"Plist: {PLIST_PATH}")
    else:
        existing = subprocess.run(["crontab", "-l"], capture_output=True, text=True, check=False)
        installed = existing.returncode == 0 and CRON_MARKER in existing.stdout
        print(f"Scheduler: cron ({'installed' if installed else 'not installed'})")

    hook_script = str(SCRIPTS_DIR / "leftover_record_usage.sh")
    hook_configured = False
    if CLAUDE_SETTINGS_PATH.exists():
        try:
            settings = json.loads(CLAUDE_SETTINGS_PATH.read_text(encoding="utf-8"))
            cmd = str((settings.get("statusLine") or {}).get("command") or "")
            hook_configured = "leftover_record_usage.sh" in cmd
        except Exception:
            pass
    state = "configured" if hook_configured else "not configured"
    print(f"Claude Code statusLine hook: {state} ({hook_script})")


def install_statusline(*, force: bool = False) -> None:
    hook_script = SCRIPTS_DIR / "leftover_record_usage.sh"
    os.chmod(hook_script, 0o755)
    CLAUDE_SETTINGS_PATH.parent.mkdir(parents=True, exist_ok=True)
    settings: dict[str, Any] = {}
    if CLAUDE_SETTINGS_PATH.exists():
        settings = json.loads(CLAUDE_SETTINGS_PATH.read_text(encoding="utf-8"))

    existing = settings.get("statusLine")
    if existing and not force and "leftover_record_usage.sh" not in str(existing):
        print("Existing statusLine detected in ~/.claude/settings.json:")
        print(json.dumps(existing, indent=2))
        print("\nTo preserve it while caching usage, chain it or re-run with --force:")
        print(f'  "{hook_script}"')
        return

    settings["statusLine"] = {"type": "command", "command": str(hook_script)}
    CLAUDE_SETTINGS_PATH.write_text(json.dumps(settings, indent=2) + "\n", encoding="utf-8")
    print(f"Configured statusLine hook in {CLAUDE_SETTINGS_PATH}.")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Manage the sci-leftover background watcher and statusLine hook."
    )
    sub = parser.add_subparsers(dest="action", required=True)

    p_install = sub.add_parser("install", help="Install the periodic zero-token watcher")
    p_install.add_argument(
        "--interval", type=int, default=15, help="Check interval in minutes (default: 15)"
    )

    sub.add_parser("uninstall", help="Remove the periodic watcher")
    sub.add_parser("status", help="Show watcher and statusLine hook status")

    p_sl = sub.add_parser(
        "install-statusline", help="Install leftover_record_usage.sh into ~/.claude/settings.json"
    )
    p_sl.add_argument("--force", action="store_true", help="Overwrite an existing statusLine")

    args = parser.parse_args(argv)
    if args.action == "install":
        if platform.system() == "Darwin":
            install_launchd(args.interval)
        else:
            install_cron(args.interval)
    elif args.action == "uninstall":
        if platform.system() == "Darwin":
            uninstall_launchd()
        else:
            uninstall_cron()
    elif args.action == "status":
        show_status()
    elif args.action == "install-statusline":
        install_statusline(force=args.force)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
