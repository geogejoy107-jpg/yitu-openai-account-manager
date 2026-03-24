#!/usr/bin/env python3
from __future__ import annotations

import base64
import json
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

from yitu_skill_config import build_settings

SETTINGS = build_settings(__file__)
PATHS = SETTINGS["paths"]

WORKSPACE = Path(SETTINGS["workspace_dir"])
OPENCLAW_SCRIPT = Path(SETTINGS["scripts"]["multi_account"])
OPENCLAW_HOME = Path(PATHS["openclaw_home"]).expanduser()
ACCOUNTS_META_FILE = OPENCLAW_HOME / "openai-codex-accounts" / "accounts.json"
STATE_DIR = Path(
    os.environ.get("YITU_CODEX_OPENCLAW_SYNC_STATE_DIR", PATHS["state_dir"])
).expanduser()
SYNC_STATUS_FILE = STATE_DIR / "yitu-codex-openclaw-sync-status.json"
AUTO_SWITCH_STATUS_FILE = STATE_DIR / "yitu-openai-auto-switch-status.json"
ERROR_WATCH_STATUS_FILE = STATE_DIR / "yitu-openai-error-watch-status.json"
MANUAL_HOLD_FILE = STATE_DIR / "yitu-openai-manual-hold.json"
COCKPIT_CURRENT_FILE = Path(PATHS["cockpit_runtime_home"]) / "current_account.json"
CODEX_HOME = Path(os.environ.get("CODEX_HOME", PATHS["codex_home"])).expanduser()
CODEX_AUTH_FILE = Path(os.environ.get("CODEX_AUTH_FILE", str(CODEX_HOME / "auth.json"))).expanduser()


def load_json(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text())
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def read_accounts_meta() -> dict[str, Any]:
    return load_json(ACCOUNTS_META_FILE)


def decode_jwt_payload(token: str | None) -> dict[str, Any]:
    if not token or token.count(".") != 2:
        return {}
    try:
        payload = token.split(".")[1]
        payload += "=" * (-len(payload) % 4)
        raw = base64.urlsafe_b64decode(payload.encode("utf-8"))
        return json.loads(raw.decode("utf-8"))
    except Exception:
        return {}


def read_codex_current() -> dict[str, Any]:
    source = load_json(CODEX_AUTH_FILE)
    tokens = source.get("tokens") or {}
    id_payload = decode_jwt_payload(tokens.get("id_token"))
    access_payload = decode_jwt_payload(tokens.get("access_token"))
    return {
        "email": id_payload.get("email") or access_payload.get("email"),
        "accountId": tokens.get("account_id"),
        "lastRefresh": source.get("last_refresh"),
        "path": str(CODEX_AUTH_FILE),
    }


def read_cockpit_app_account() -> dict[str, Any]:
    data = load_json(COCKPIT_CURRENT_FILE)
    if not data:
        return {}
    return {
        "email": data.get("email"),
        "updatedAt": data.get("updated_at"),
        "path": str(COCKPIT_CURRENT_FILE),
    }


def read_manual_hold() -> dict[str, Any]:
    data = load_json(MANUAL_HOLD_FILE)
    if not data:
        return {}
    now = int(time.time())
    hold_until = int(data.get("holdUntil") or 0)
    if hold_until <= now:
        return {}
    return {
        **data,
        "remainingSeconds": hold_until - now,
        "path": str(MANUAL_HOLD_FILE),
    }


def reconcile_manual_hold(status_payload: dict[str, Any], manual_hold: dict[str, Any]) -> dict[str, Any]:
    payload = dict(status_payload or {})
    if manual_hold:
        payload["manualHold"] = manual_hold
        return payload
    if payload.get("lastResult") == "manual-hold":
        payload.pop("manualHold", None)
        payload["lastResult"] = "stale-manual-hold-cleared"
        payload["message"] = "Manual hold file is no longer present; cleared stale hold status"
    return payload


def build_alignment(openclaw_status: dict[str, Any], codex_current: dict[str, Any], cockpit_app_account: dict[str, Any]) -> dict[str, Any]:
    openclaw_email = openclaw_status.get("email")
    openclaw_account_id = openclaw_status.get("accountId")
    codex_email = codex_current.get("email")
    codex_account_id = codex_current.get("accountId")
    cockpit_email = cockpit_app_account.get("email")
    matches_codex = bool(openclaw_email and codex_email and openclaw_email == codex_email)
    if matches_codex and openclaw_account_id and codex_account_id:
        matches_codex = str(openclaw_account_id) == str(codex_account_id)
    return {
        "openclawMatchesCodex": matches_codex,
        "openclawMatchesCockpitAppAccount": (
            bool(openclaw_email and cockpit_email and openclaw_email == cockpit_email)
            if cockpit_email
            else None
        ),
    }


def normalize_effective_active(
    status: dict[str, Any],
    sync_status: dict[str, Any],
    auto_switch_status: dict[str, Any],
) -> dict[str, Any]:
    result = dict(status)
    meta = read_accounts_meta()
    accounts = (meta.get("accounts") or {}) if isinstance(meta, dict) else {}
    top_active = result.get("active")
    sync_name = ((sync_status.get("lastSyncedAccount") or {}).get("name") if isinstance(sync_status, dict) else None)
    auto_name = (auto_switch_status.get("activeAccount") if isinstance(auto_switch_status, dict) else None)

    effective_name = None
    if sync_name and auto_name and sync_name == auto_name:
        effective_name = sync_name
    elif sync_name:
        effective_name = sync_name
    elif auto_name:
        effective_name = auto_name

    if not effective_name or effective_name == top_active:
        return result

    info = (accounts.get(effective_name) or {}) if isinstance(accounts, dict) else {}
    result["reportedActive"] = top_active
    result["active"] = effective_name
    if info.get("email"):
        result["email"] = info.get("email")
    if info.get("accountId"):
        result["accountId"] = info.get("accountId")
    if info.get("planType"):
        result["planType"] = info.get("planType")
    if info.get("authSourceKind"):
        result["authSourceKind"] = info.get("authSourceKind")
    if info.get("authSourcePath"):
        result["authSourcePath"] = info.get("authSourcePath")
    if info.get("authCachePath"):
        result["authCachePath"] = info.get("authCachePath")
    result["effectiveActiveSource"] = "sync+auto-switch"
    return result


def main() -> int:
    cmd = [sys.executable, str(OPENCLAW_SCRIPT), "status", *sys.argv[1:]]
    proc = subprocess.run(cmd, capture_output=True, text=True)
    if proc.returncode != 0:
        if proc.stdout:
            print(proc.stdout, end="")
        if proc.stderr:
            print(proc.stderr, end="", file=sys.stderr)
        return proc.returncode

    try:
        status = json.loads(proc.stdout)
    except Exception:
        print(proc.stdout, end="")
        return 0

    sync_status = load_json(SYNC_STATUS_FILE)
    auto_switch_status = load_json(AUTO_SWITCH_STATUS_FILE)
    error_watch_status = load_json(ERROR_WATCH_STATUS_FILE)
    manual_hold = read_manual_hold()
    codex_current = read_codex_current()
    cockpit_app_account = read_cockpit_app_account()
    status["sync"] = {
        "service": "com.yitu.codex-openclaw-sync",
        "stateFile": str(SYNC_STATUS_FILE),
        **sync_status,
    } if sync_status else {
        "service": "com.yitu.codex-openclaw-sync",
        "stateFile": str(SYNC_STATUS_FILE),
        "lastResult": "unknown",
        "lastMessage": "No recorded Codex/OpenClaw sync yet",
    }
    auto_switch_payload = {
        "service": "com.yitu.openai-auto-switch",
        "stateFile": str(AUTO_SWITCH_STATUS_FILE),
        **auto_switch_status,
    } if auto_switch_status else {
        "service": "com.yitu.openai-auto-switch",
        "stateFile": str(AUTO_SWITCH_STATUS_FILE),
        "lastResult": "unknown",
        "lastMessage": "No recorded OpenAI auto-switch run yet",
    }
    error_watch_payload = {
        "service": "com.yitu.openai-error-watch",
        "stateFile": str(ERROR_WATCH_STATUS_FILE),
        **error_watch_status,
    } if error_watch_status else {
        "service": "com.yitu.openai-error-watch",
        "stateFile": str(ERROR_WATCH_STATUS_FILE),
        "lastResult": "unknown",
        "lastMessage": "No recorded OpenClaw error-watch run yet",
    }
    status = normalize_effective_active(status, sync_status, auto_switch_status)
    status["autoSwitch"] = reconcile_manual_hold(auto_switch_payload, manual_hold)
    status["errorWatch"] = reconcile_manual_hold(error_watch_payload, manual_hold)
    status["codexCurrent"] = codex_current
    if cockpit_app_account:
        status["cockpitAppAccount"] = cockpit_app_account
    if manual_hold:
        status["manualHold"] = manual_hold
    status["alignment"] = build_alignment(status, codex_current, cockpit_app_account)
    print(json.dumps(status, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
