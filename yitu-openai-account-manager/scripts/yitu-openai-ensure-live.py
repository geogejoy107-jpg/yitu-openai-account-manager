#!/usr/bin/env python3
from __future__ import annotations

import argparse
import fcntl
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

from yitu_skill_config import build_settings

SETTINGS = build_settings(__file__)
PATHS = SETTINGS["paths"]

WORKSPACE = Path(SETTINGS["workspace_dir"])
OPENCLAW_SCRIPT = Path(SETTINGS["scripts"]["multi_account"])
SYNC_SCRIPT = Path(SETTINGS["scripts"]["sync"])
COCKPIT_CLI_SCRIPT = Path(SETTINGS["scripts"]["cockpit_cli"])
STATE_DIR = Path(
    os.environ.get("YITU_CODEX_OPENCLAW_SYNC_STATE_DIR", PATHS["state_dir"])
).expanduser()
SYNC_STATUS_FILE = STATE_DIR / "yitu-codex-openclaw-sync-status.json"
LOCK_FILE = STATE_DIR / "yitu-openai-ensure-live.lock"


def parse_args() -> tuple[argparse.Namespace, list[str]]:
    parser = argparse.ArgumentParser(
        description="Best-effort Codex->OpenClaw repair entrypoint for runtime account switching"
    )
    parser.add_argument("--json", action="store_true", help="Emit merged JSON output")
    args, forward = parser.parse_known_args()
    return args, forward


def run_json_command(cmd: list[str], *, timeout_sec: int) -> tuple[int, str, str, dict[str, Any] | None]:
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout_sec)
    except subprocess.TimeoutExpired as exc:
        stdout = (exc.stdout or "").strip() if isinstance(exc.stdout, str) else ""
        stderr = (exc.stderr or "").strip() if isinstance(exc.stderr, str) else ""
        stderr = stderr or f"command timed out after {timeout_sec}s"
        return 124, stdout, stderr, None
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
    return proc.returncode, stdout, stderr, payload


def load_json(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text())
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def try_acquire_lock() -> Any | None:
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    handle = LOCK_FILE.open("a+", encoding="utf-8")
    try:
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        handle.close()
        return None
    handle.seek(0)
    handle.truncate(0)
    handle.write(str(os.getpid()))
    handle.flush()
    return handle


def classify_sync_result(text: str) -> str:
    if "还没有对应的 OpenClaw 账号" in text:
        return "unknown-account"
    if "Codex auth file not found" in text:
        return "codex-auth-missing"
    return "sync-error"


def normalize_sync_payload(
    rc: int,
    stdout: str,
    stderr: str,
    payload: dict[str, Any] | None,
) -> dict[str, Any]:
    data = dict(payload or {})
    text = (
        data.get("lastMessage")
        or data.get("message")
        or data.get("error")
        or stdout
        or stderr
        or "sync finished"
    )
    if "lastResult" not in data:
        data["lastResult"] = "synced" if rc == 0 else classify_sync_result(text)
    data["ok"] = bool(
        data.get("ok", rc == 0 or data.get("lastResult") in {"synced", "unknown-account", "codex-auth-missing"})
    )
    data["exitCode"] = int(rc)
    data["lastMessage"] = text
    if not data.get("ok") and data["lastResult"] in {"unknown-account", "codex-auth-missing"}:
        data["nonFatal"] = True
    if data["lastResult"] == "sync-error" and not payload:
        status_payload = load_json(SYNC_STATUS_FILE)
        if status_payload:
            data.setdefault("statusFile", str(SYNC_STATUS_FILE))
            data.setdefault("status", status_payload)
    return data


def main() -> int:
    args, auto_args = parse_args()
    lock_handle = try_acquire_lock()
    if lock_handle is None:
        merged = {
            "entrypoint": "ensure-live",
            "ok": True,
            "mode": "busy",
            "lockFile": str(LOCK_FILE),
            "message": "Another ensure-live run is already in progress; skipping overlapping repair attempt",
        }
        if args.json:
            print(json.dumps(merged, ensure_ascii=False, indent=2))
        else:
            print(merged["message"])
        return 0
    auto_args = [arg for arg in auto_args if arg != "--json"]
    if "--no-fallback-model-switch" not in auto_args:
        auto_args.append("--no-fallback-model-switch")
    if "--force-current-runtime-probe" not in auto_args:
        auto_args.append("--force-current-runtime-probe")
    if "--inactive-minutes" not in auto_args:
        auto_args.extend([
            "--inactive-minutes",
            os.environ.get("YITU_OPENAI_AUTO_SWITCH_INACTIVE_MINUTES", "0"),
        ])
    sync_timeout_sec = int(os.environ.get("YITU_ENSURE_LIVE_SYNC_TIMEOUT_SECONDS", "30"))
    auto_timeout_sec = int(os.environ.get("YITU_ENSURE_LIVE_AUTO_TIMEOUT_SECONDS", "360"))
    scan_timeout_sec = int(os.environ.get("YITU_ENSURE_LIVE_SCAN_TIMEOUT_SECONDS", "480"))

    try:
        sync_rc, sync_stdout, sync_stderr, sync_payload = run_json_command(
            [sys.executable, str(SYNC_SCRIPT), "--json", "--no-create"],
            timeout_sec=sync_timeout_sec,
        )
        sync_data = normalize_sync_payload(sync_rc, sync_stdout, sync_stderr, sync_payload)

        auto_rc, auto_stdout, auto_stderr, auto_payload = run_json_command(
            [sys.executable, str(OPENCLAW_SCRIPT), "auto", "--json", *auto_args],
            timeout_sec=auto_timeout_sec,
        )
        if not auto_payload:
            merged = {
                "entrypoint": "ensure-live",
                "sync": sync_data,
                "ok": False,
                "mode": "auto-error",
                "message": auto_stderr or auto_stdout or "auto failed",
            }
            if args.json:
                print(json.dumps(merged, ensure_ascii=False, indent=2))
            else:
                print(merged["message"], file=sys.stderr)
            return auto_rc or 1

        should_scan = auto_payload.get("mode") == "no-eligible-account"
        scan_data: dict[str, Any] | None = None
        if should_scan:
            scan_rc, scan_stdout, scan_stderr, scan_payload = run_json_command(
                [
                    sys.executable,
                    str(COCKPIT_CLI_SCRIPT),
                    "scan-switch",
                    "--json",
                    "--hold-seconds",
                    os.environ.get("YITU_OPENAI_MANUAL_HOLD_SECONDS", "300"),
                ],
                timeout_sec=scan_timeout_sec,
            )
            if scan_payload:
                scan_data = {
                    "exitCode": int(scan_rc),
                    **scan_payload,
                }
            else:
                scan_data = {
                    "exitCode": int(scan_rc),
                    "ok": False,
                    "mode": "scan-error",
                    "message": scan_stderr or scan_stdout or "cockpit scan-switch failed",
                }
            if scan_data.get("ok") and scan_data.get("mode") == "account":
                merged = {
                    "entrypoint": "ensure-live",
                    "sync": sync_data,
                    "auto": auto_payload,
                    "scanSwitch": scan_data,
                    **scan_data,
                }
                if args.json:
                    print(json.dumps(merged, ensure_ascii=False, indent=2))
                else:
                    print(str(merged.get("message") or "ensure-live completed"))
                return 0

        merged = {
            "entrypoint": "ensure-live",
            "sync": sync_data,
            **auto_payload,
        }
        if scan_data is not None:
            merged["scanSwitch"] = scan_data
        if not sync_data.get("ok"):
            merged["syncWarning"] = sync_data.get("lastMessage")

        if args.json:
            print(json.dumps(merged, ensure_ascii=False, indent=2))
        else:
            message = str(merged.get("message") or "").strip() or "ensure-live completed"
            sync_note = ""
            if not sync_data.get("ok"):
                sync_note = f" | sync={sync_data.get('lastResult')}"
            print(f"{message}{sync_note}")

        if auto_rc != 0:
            return auto_rc
        if merged.get("mode") == "no-eligible-account":
            return 1
        return 0
    finally:
        try:
            fcntl.flock(lock_handle.fileno(), fcntl.LOCK_UN)
        except Exception:
            pass
        try:
            lock_handle.close()
        except Exception:
            pass


if __name__ == "__main__":
    raise SystemExit(main())
