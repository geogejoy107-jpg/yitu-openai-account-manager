#!/usr/bin/env python3
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

from yitu_skill_config import build_settings

SETTINGS = build_settings(__file__)
PATHS = SETTINGS["paths"]

WORKSPACE = Path(SETTINGS["workspace_dir"])
STATE_DIR = Path(
    os.environ.get("YITU_CODEX_OPENCLAW_SYNC_STATE_DIR", PATHS["state_dir"])
).expanduser()
STATUS_FILE = STATE_DIR / "yitu-openai-error-watch-status.json"
MANUAL_HOLD_FILE = STATE_DIR / "yitu-openai-manual-hold.json"
WRAPPER = Path(SETTINGS["scripts"]["account_manager"])
GATEWAY_ERR_LOG = Path.home() / ".openclaw/logs/gateway.err.log"
GATEWAY_ERR_LOG = Path(
    os.environ.get("YITU_OPENAI_ERROR_WATCH_LOG_FILE", str(GATEWAY_ERR_LOG))
).expanduser()

LANE_RE = re.compile(r'lane=([^ "\']+)')
RUN_ID_RE = re.compile(r'runId=([^ "\']+)')
TRIGGERS: list[tuple[str, re.Pattern[str]]] = [
    ("refresh-token-reused", re.compile(r"refresh_token_reused", re.IGNORECASE)),
    ("oauth-refresh-failed", re.compile(r"oauth token refresh failed", re.IGNORECASE)),
    ("reauth-required", re.compile(r"re-authenticate|please try signing in again", re.IGNORECASE)),
    ("usage-limit", re.compile(r"api rate limit reached|usage limit|rate limit reached|too many requests", re.IGNORECASE)),
]


def load_json(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text())
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def save_status(payload: dict[str, Any]) -> None:
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    STATUS_FILE.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


def read_manual_hold(now: int) -> dict[str, Any] | None:
    data = load_json(MANUAL_HOLD_FILE)
    hold_until = int(data.get("holdUntil") or 0)
    if hold_until <= now:
        return None
    return {
        **data,
        "remainingSeconds": hold_until - now,
    }


def read_new_log_lines(path: Path, offset: int, inode: int | None) -> tuple[list[str], int, int | None]:
    if not path.exists():
        return [], 0, None
    stat = path.stat()
    current_inode = int(getattr(stat, "st_ino", 0) or 0)
    current_offset = int(offset or 0)
    if inode and inode != current_inode:
        current_offset = 0
    if current_offset > stat.st_size:
        current_offset = 0
    with path.open("r", encoding="utf-8", errors="ignore") as fh:
        fh.seek(current_offset)
        data = fh.read()
        new_offset = fh.tell()
    return data.splitlines(), new_offset, current_inode


def classify_trigger(line: str) -> str | None:
    for reason, pattern in TRIGGERS:
        if pattern.search(line):
            return reason
    return None


def extract_lane(line: str) -> str | None:
    match = LANE_RE.search(line)
    if match:
        return match.group(1)
    run_id_match = RUN_ID_RE.search(line)
    if not run_id_match:
        return None
    run_id = run_id_match.group(1)
    if "agent:main:" in run_id:
        return "main"
    if "agent:orchestrator:" in run_id:
        return "orchestrator"
    if "agent:builder:" in run_id:
        return "builder"
    if ":cron:" in run_id or run_id.startswith("cron:"):
        return "cron"
    return None


def trigger_fingerprint(trigger: dict[str, Any]) -> str:
    lane = str(trigger.get("lane") or "unknown")
    reason = str(trigger.get("reason") or "unknown")
    return f"{reason}::{lane}"


def build_ensure_live_command() -> list[str]:
    cmd = [
        str(WRAPPER),
        "ensure-live",
        "--json",
        "--recovery-mode",
        "--no-fallback-model-switch",
        "--inactive-minutes",
        os.environ.get("YITU_OPENAI_AUTO_SWITCH_INACTIVE_MINUTES", "0"),
    ]
    for env_key, flag in (
        ("YITU_OPENAI_AUTO_SWITCH_FIVE_HOUR_SWITCH_AT", "--five-hour-switch-at"),
        ("YITU_OPENAI_AUTO_SWITCH_FIVE_HOUR_HARD_SWITCH_AT", "--five-hour-hard-switch-at"),
        ("YITU_OPENAI_AUTO_SWITCH_WEEKLY_SWITCH_AT", "--weekly-switch-at"),
        ("YITU_OPENAI_AUTO_SWITCH_WEEKLY_HARD_SWITCH_AT", "--weekly-hard-switch-at"),
    ):
        value = os.environ.get(env_key)
        if value:
            cmd.extend([flag, value])
    return cmd


def main() -> int:
    now = int(time.time())
    debounce_sec = int(os.environ.get("YITU_OPENAI_ERROR_WATCH_DEBOUNCE_SECONDS", "90"))
    max_captured_lines = int(os.environ.get("YITU_OPENAI_ERROR_WATCH_CAPTURE_LINES", "6"))
    ensure_live_timeout_sec = int(os.environ.get("YITU_OPENAI_ERROR_WATCH_ENSURE_LIVE_TIMEOUT_SECONDS", "75"))
    prev = load_json(STATUS_FILE)
    if not prev and GATEWAY_ERR_LOG.exists() and os.environ.get("YITU_OPENAI_ERROR_WATCH_BOOTSTRAP_TRIGGER") != "1":
        stat = GATEWAY_ERR_LOG.stat()
        save_status({
            "service": "com.yitu.openai-error-watch",
            "lastCheckedAt": now,
            "lastResult": "bootstrap",
            "message": "Initialized error-watch at current end-of-log; historical errors were not replayed",
            "logPath": str(GATEWAY_ERR_LOG),
            "logOffset": int(stat.st_size),
            "logInode": int(getattr(stat, "st_ino", 0) or 0),
        })
        return 0
    lines, offset, inode = read_new_log_lines(
        GATEWAY_ERR_LOG,
        int(prev.get("logOffset") or 0),
        int(prev.get("logInode") or 0) or None,
    )

    matches: list[dict[str, Any]] = []
    for line in lines:
        reason = classify_trigger(line)
        if not reason:
            continue
        matches.append({
            "reason": reason,
            "lane": extract_lane(line),
            "line": line.strip()[:4000],
        })

    base_status: dict[str, Any] = {
        "service": "com.yitu.openai-error-watch",
        "lastCheckedAt": now,
        "logPath": str(GATEWAY_ERR_LOG),
        "logOffset": offset,
        "logInode": inode,
    }
    manual_hold = read_manual_hold(now)
    if manual_hold:
        save_status({
            **base_status,
            "lastResult": "manual-hold",
            "manualHold": manual_hold,
            "message": f"Skipping error-triggered recovery during manual hold for {manual_hold.get('openclawName') or manual_hold.get('email') or 'unknown'} ({manual_hold.get('remainingSeconds')}s left)",
        })
        return 0

    if not matches:
        save_status({
            **base_status,
            "lastResult": "no-trigger",
            "message": "No new OpenClaw auth/quota errors matched recovery rules",
        })
        return 0

    trigger = matches[-1]
    fingerprint = trigger_fingerprint(trigger)
    last_fingerprint = str(prev.get("lastTriggerFingerprint") or "")
    last_trigger_at = int(prev.get("lastTriggerAt") or 0)
    if fingerprint == last_fingerprint and now - last_trigger_at < debounce_sec:
        save_status({
            **base_status,
            "lastResult": "cooldown",
            "lastTriggerAt": last_trigger_at,
            "lastTriggerFingerprint": last_fingerprint,
            "trigger": trigger,
            "message": f"Skipping duplicate recovery trigger within {debounce_sec}s cooldown",
        })
        return 0

    cmd = build_ensure_live_command()
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=ensure_live_timeout_sec)
    except subprocess.TimeoutExpired as exc:
        save_status({
            **base_status,
            "lastResult": "trigger-timeout",
            "lastTriggerAt": now,
            "lastTriggerFingerprint": fingerprint,
            "trigger": trigger,
            "recentMatches": matches[-max_captured_lines:],
            "message": f"ensure-live exceeded {ensure_live_timeout_sec}s timeout",
            "ensureLiveStdout": ((exc.stdout or "")[:8000] if isinstance(exc.stdout, str) else ""),
            "ensureLiveStderr": ((exc.stderr or "")[:8000] if isinstance(exc.stderr, str) else ""),
        })
        return 1
    stdout = (proc.stdout or "").strip()
    stderr = (proc.stderr or "").strip()
    payload = None
    if stdout:
        try:
            data = json.loads(stdout)
            if isinstance(data, dict):
                payload = data
        except Exception:
            payload = None

    result = {
        **base_status,
        "lastResult": "triggered" if payload else "trigger-error",
        "lastTriggerAt": now,
        "lastTriggerFingerprint": fingerprint,
        "trigger": trigger,
        "recentMatches": matches[-max_captured_lines:],
        "ensureLiveExitCode": int(proc.returncode),
        "ensureLiveStdout": stdout[:8000],
        "ensureLiveStderr": stderr[:8000],
        "message": (
            (payload or {}).get("message")
            or stderr
            or stdout
            or "ensure-live finished"
        ),
    }
    if payload:
        result["ensureLive"] = payload
    save_status(result)
    return 0 if payload else (proc.returncode or 1)


if __name__ == "__main__":
    raise SystemExit(main())
