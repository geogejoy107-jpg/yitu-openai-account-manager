#!/usr/bin/env python3
from __future__ import annotations

import argparse
import base64
import json
import os
import shutil
import subprocess
import sys
import textwrap
import time
import re
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from yitu_skill_config import build_settings

SETTINGS = build_settings(__file__)
PATHS = SETTINGS["paths"]
OPENCLAW_CFG = SETTINGS["openclaw"]
COCKPIT_CFG = SETTINGS["cockpit"]

COCKPIT_LEGACY_HOME = Path(PATHS["cockpit_legacy_home"])
COCKPIT_RUNTIME_HOME = Path(PATHS["cockpit_runtime_home"])
COCKPIT_INDEX_FILE = COCKPIT_LEGACY_HOME / "codex_accounts.json"
COCKPIT_ACCOUNTS_DIR = COCKPIT_LEGACY_HOME / "codex_accounts"
COCKPIT_CURRENT_FILE = COCKPIT_RUNTIME_HOME / "current_account.json"
COCKPIT_RUNTIME_CONFIG = COCKPIT_RUNTIME_HOME / "config.json"
WORKSPACE = Path(SETTINGS["workspace_dir"])
SYNC_SCRIPT = Path(SETTINGS["scripts"]["sync"])
STATE_DIR = Path(os.environ.get("YITU_CODEX_OPENCLAW_SYNC_STATE_DIR", PATHS["state_dir"])).expanduser()
MANUAL_HOLD_FILE = STATE_DIR / "yitu-openai-manual-hold.json"
CODEX_HOME = Path(os.environ.get("CODEX_HOME", PATHS["codex_home"])).expanduser()
CODEX_AUTH_FILE = Path(os.environ.get("CODEX_AUTH_FILE", str(CODEX_HOME / "auth.json"))).expanduser()
OPENCLAW_META_FILE = Path.home() / ".openclaw/openai-codex-accounts/accounts.json"
COCKPIT_APP_NAME = str(COCKPIT_CFG.get("app_name", "Cockpit Tools"))
COCKPIT_PROCESS_NAME = str(COCKPIT_CFG.get("process_name", "cockpit-tools"))
COCKPIT_APP_PATH = str(COCKPIT_CFG.get("app_path", "/Applications/Cockpit Tools.app"))
COCKPIT_UI_SWITCH_TIMEOUT_SECONDS = float(os.environ.get("YITU_COCKPIT_UI_SWITCH_TIMEOUT_SECONDS", str(COCKPIT_CFG.get("ui_switch_timeout_seconds", 15))))
COCKPIT_UI_POLL_SECONDS = float(os.environ.get("YITU_COCKPIT_UI_POLL_SECONDS", str(COCKPIT_CFG.get("ui_poll_seconds", 0.25))))
COCKPIT_UI_READY_TIMEOUT_SECONDS = float(os.environ.get("YITU_COCKPIT_UI_READY_TIMEOUT_SECONDS", str(COCKPIT_CFG.get("ui_ready_timeout_seconds", 5))))
CODEX_USAGE_URL = os.environ.get("OPENCLAW_CODEX_USAGE_URL", "https://chatgpt.com/backend-api/wham/usage")
PRIMARY_AGENT = os.environ.get("OPENCLAW_PRIMARY_AGENT", str(OPENCLAW_CFG.get("primary_agent", "main")))
OPENCLAW_BIN_DEFAULT = os.environ.get("OPENCLAW_BIN", str((OPENCLAW_CFG.get("bin_candidates") or ["/opt/homebrew/bin/openclaw"])[0]))
SCAN_VERIFY_TIMEOUT_SECONDS = int(os.environ.get("YITU_COCKPIT_SCAN_VERIFY_TIMEOUT_SECONDS", str(COCKPIT_CFG.get("scan_verify_timeout_seconds", 45))))


def cockpit_native_capabilities() -> dict[str, Any]:
    cfg = load_json(COCKPIT_RUNTIME_CONFIG)
    return {
        "configPath": str(COCKPIT_RUNTIME_CONFIG),
        "present": bool(cfg),
        "codexAutoSwitchEnabled": bool(cfg.get("codex_auto_switch_enabled")),
        "openclawAuthOverwriteOnSwitch": bool(cfg.get("openclaw_auth_overwrite_on_switch")),
        "codexLaunchOnSwitch": bool(cfg.get("codex_launch_on_switch")),
    }


def load_json(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text())
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def save_json(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def resolve_openclaw_bin() -> str | None:
    configured = str(Path(OPENCLAW_BIN_DEFAULT).expanduser())
    if configured and Path(configured).is_file() and os.access(configured, os.X_OK):
        return configured
    discovered = shutil.which("openclaw")
    if discovered:
        return discovered
    return None


def clamp_percent(value: Any) -> float | None:
    try:
        num = float(value)
    except Exception:
        return None
    if num < 0:
        return 0.0
    if num > 100:
        return 100.0
    return round(num, 1)


def clear_manual_hold() -> None:
    try:
        MANUAL_HOLD_FILE.unlink()
    except FileNotFoundError:
        pass
    except Exception:
        pass


def run_osascript(script: str, *, check: bool = True, retries: int = 2) -> str:
    script = textwrap.dedent(script).strip()
    args = ["osascript"]
    for line in script.splitlines():
        if line.strip():
            args.extend(["-e", line])
    last_stdout = ""
    last_stderr = ""
    for attempt in range(retries + 1):
        proc = subprocess.run(args, capture_output=True, text=True)
        stdout = (proc.stdout or "").strip()
        stderr = (proc.stderr or "").strip()
        last_stdout = stdout
        last_stderr = stderr
        if proc.returncode == 0 or not check:
            return stdout
        transient = "Connection is invalid. (-609)" in stderr
        if transient and attempt < retries:
            time.sleep(0.4 * (attempt + 1))
            continue
        raise RuntimeError(stderr or stdout or "osascript failed")
    return last_stdout or last_stderr


def run_jxa(script: str, *, timeout: int = 10, check: bool = False) -> subprocess.CompletedProcess[str]:
    script = textwrap.dedent(script).strip()
    shell_script = f"osascript -l JavaScript <<'JXA'\n{script}\nJXA\n"
    return subprocess.run(
        ["/bin/zsh", "-lc", shell_script],
        check=check,
        capture_output=True,
        text=True,
        timeout=timeout,
    )


def apple_quote(text: str) -> str:
    return json.dumps(str(text), ensure_ascii=False)


def ensure_cockpit_running() -> None:
    subprocess.run(["open", "-a", COCKPIT_APP_PATH], check=False, capture_output=True, text=True)
    time.sleep(0.6)


def restart_cockpit_frontend() -> dict[str, Any]:
    quit_proc = subprocess.run(
        ["osascript", "-e", f'tell application {apple_quote(COCKPIT_APP_NAME)} to quit'],
        check=False,
        capture_output=True,
        text=True,
    )
    time.sleep(0.8)
    open_proc = subprocess.run(
        ["open", "-a", COCKPIT_APP_PATH],
        check=False,
        capture_output=True,
        text=True,
    )
    time.sleep(1.2)
    return {
        "quitExitCode": int(quit_proc.returncode),
        "quitStderr": (quit_proc.stderr or "").strip()[:500],
        "openExitCode": int(open_proc.returncode),
        "openStderr": (open_proc.stderr or "").strip()[:500],
    }


def parse_positions(raw: str) -> list[tuple[int, int]]:
    nums = [int(part) for part in re.findall(r"-?\d+", raw or "")]
    return list(zip(nums[0::2], nums[1::2]))


def decode_jwt_payload(token: str | None) -> dict[str, Any]:
    if not token or token.count(".") != 2:
        return {}
    try:
        payload = token.split(".")[1]
        payload += "=" * (-len(payload) % 4)
        return json.loads(base64.urlsafe_b64decode(payload.encode("utf-8")))
    except Exception:
        return {}


def cockpit_ui_prepare() -> None:
    ensure_cockpit_running()


def cockpit_web_root_jxa() -> str:
    return textwrap.dedent(
        f"""
        const cockpit = Application({json.dumps(COCKPIT_APP_NAME)});
        try {{ cockpit.activate(); }} catch (e) {{}}
        delay(0.2);
        const se = Application('System Events');
        const root = se.processes
          .byName({json.dumps(COCKPIT_PROCESS_NAME)})
          .windows[0]
          .groups[0]
          .groups[0]
          .scrollAreas[0]
          .uiElements[0];
        """
    ).strip()


def cockpit_static_text_positions(text: str) -> list[tuple[int, int]]:
    script = f"""
    const target = {json.dumps(text)};
    {cockpit_web_root_jxa()}
    const out = [];
    for (const el of root.staticTexts()) {{
      let name = null;
      let pos = null;
      try {{ name = el.name(); }} catch (e) {{}}
      if (name !== target) continue;
      try {{ pos = el.position(); }} catch (e) {{}}
      if (!Array.isArray(pos) || pos.length < 2) continue;
      out.push([Number(pos[0]), Number(pos[1])]);
    }}
    console.log(JSON.stringify(out));
    """
    proc = run_jxa(script, timeout=10, check=False)
    raw = (proc.stdout or "").strip()
    try:
        data = json.loads(raw) if raw else []
    except Exception:
        data = []
    return [(int(pos[0]), int(pos[1])) for pos in data if isinstance(pos, list) and len(pos) >= 2]


def cockpit_switch_button_positions() -> list[tuple[int, int]]:
    deadline = time.time() + COCKPIT_UI_READY_TIMEOUT_SECONDS
    while True:
        script = f"""
        {cockpit_web_root_jxa()}
        const out = [];
        for (const el of root.buttons()) {{
          let name = null;
          let description = null;
          let pos = null;
          try {{ name = el.name(); }} catch (e) {{}}
          try {{ description = el.description(); }} catch (e) {{}}
          if (name !== '切换' && description !== '切换') continue;
          try {{ pos = el.position(); }} catch (e) {{}}
          if (!Array.isArray(pos) || pos.length < 2) continue;
          out.push([Number(pos[0]), Number(pos[1])]);
        }}
        console.log(JSON.stringify(out));
        """
        proc = run_jxa(script, timeout=10, check=False)
        raw = (proc.stdout or "").strip()
        try:
            data = json.loads(raw) if raw else []
        except Exception:
            data = []
        positions = [(int(pos[0]), int(pos[1])) for pos in data if isinstance(pos, list) and len(pos) >= 2]
        if positions or time.time() >= deadline:
            return positions
        time.sleep(COCKPIT_UI_POLL_SECONDS)


def same_column(text_pos: tuple[int, int], button_pos: tuple[int, int]) -> bool:
    return (text_pos[0] >= 500) == (button_pos[0] >= 600)


def map_text_position_to_switch_button(
    text_pos: tuple[int, int],
    switch_positions: list[tuple[int, int]],
) -> tuple[int, int] | None:
    if not switch_positions:
        return None
    same_col = [pos for pos in switch_positions if same_column(text_pos, pos)]
    candidates = same_col or switch_positions
    forward = [pos for pos in candidates if pos[1] >= text_pos[1]]
    ranked = forward or candidates
    return min(
        ranked,
        key=lambda pos: (
            max(0, pos[1] - text_pos[1]),
            abs(pos[0] - text_pos[0]),
            abs(pos[1] - text_pos[1]),
        ),
    )


def read_cockpit_runtime_state() -> dict[str, Any]:
    index = load_json(COCKPIT_INDEX_FILE)
    auth = load_json(CODEX_AUTH_FILE)
    tokens = auth.get("tokens") or {}
    id_payload = decode_jwt_payload(tokens.get("id_token"))
    access_payload = decode_jwt_payload(tokens.get("access_token"))
    access_auth = access_payload.get("https://api.openai.com/auth") or {}
    access_profile = access_payload.get("https://api.openai.com/profile") or {}
    return {
        "currentAccountId": index.get("current_account_id"),
        "codexAuthId": auth.get("id"),
        "codexAuthEmail": auth.get("email") or id_payload.get("email") or access_profile.get("email"),
        "codexAuthAccountId": (
            tokens.get("account_id")
            or auth.get("account_id")
            or auth.get("accountId")
            or access_auth.get("chatgpt_account_id")
        ),
    }


def cockpit_target_reached(entry: dict[str, Any]) -> bool:
    state = read_cockpit_runtime_state()
    target_id = entry.get("id")
    target_email = entry.get("email")
    target_account_id = entry.get("account_id")
    if state.get("currentAccountId") != target_id:
        return False
    auth_id = state.get("codexAuthId")
    if auth_id:
        return auth_id == target_id
    auth_email = state.get("codexAuthEmail")
    auth_account_id = state.get("codexAuthAccountId")
    if auth_email:
        if target_email and target_email != auth_email:
            return False
        if target_account_id and auth_account_id and str(target_account_id) != str(auth_account_id):
            return False
        return True
    return False


def score_switch_candidates(entry: dict[str, Any]) -> list[dict[str, Any]]:
    switch_positions = cockpit_switch_button_positions()
    if not switch_positions:
        raise RuntimeError("Cockpit GUI did not expose any Codex switch buttons")

    markers: list[tuple[str, str | None, int]] = [
        # Prefer email over accountId. In this machine there are multiple
        # same-accountId/different-email pairs, and the GUI card we need is
        # the one that matches the exact visible email first.
        ("email", entry.get("email"), 10),
        ("accountId", entry.get("account_id"), 8),
        ("accountName", entry.get("account_name"), 3),
    ]
    scores: dict[tuple[int, int], dict[str, Any]] = {}
    for marker_kind, marker_value, weight in markers:
        value = (marker_value or "").strip()
        if not value:
            continue
        for text_pos in cockpit_static_text_positions(value):
            switch_pos = map_text_position_to_switch_button(text_pos, switch_positions)
            if switch_pos is None:
                continue
            bucket = scores.setdefault(switch_pos, {
                "position": list(switch_pos),
                "score": 0,
                "markers": set(),
                "matches": [],
            })
            bucket["score"] += weight
            bucket["markers"].add(marker_kind)
            bucket["matches"].append({
                "kind": marker_kind,
                "value": value,
                "textPosition": list(text_pos),
            })
    ranked = sorted(
        (
            {
                **payload,
                "markerCount": len(payload["markers"]),
                "markers": sorted(payload["markers"]),
            }
            for payload in scores.values()
        ),
        key=lambda item: (
            -int(item.get("score") or 0),
            -int(item.get("markerCount") or 0),
            int((item.get("position") or [0, 0])[1]),
            int((item.get("position") or [0, 0])[0]),
        ),
    )
    if not ranked:
        raise RuntimeError(
            f"Could not map Cockpit card for {entry.get('id')}<{entry.get('email') or 'unknown'}>"
        )
    return ranked


def click_switch_button(position: tuple[int, int]) -> None:
    x, y = position
    ensure_cockpit_running()
    script = f"""
    {cockpit_web_root_jxa()}
    let matched = false;
    for (const el of root.buttons()) {{
      let name = '';
      let description = '';
      let position = null;
      try {{ name = el.name(); }} catch (e) {{}}
      try {{ description = el.description(); }} catch (e) {{}}
      try {{ position = el.position(); }} catch (e) {{}}
      if (name !== '切换' && description !== '切换') continue;
      if (!Array.isArray(position) || position.length < 2) continue;
      if (Number(position[0]) !== {x} || Number(position[1]) !== {y}) continue;
      el.actions.byName('AXPress').perform();
      matched = true;
      break;
    }}
    if (!matched) throw new Error('switch-button-not-found');
    """
    run_jxa(script, timeout=10, check=True)


def switch_account_via_cockpit_gui(entry: dict[str, Any]) -> dict[str, Any]:
    cockpit_ui_prepare()
    if cockpit_target_reached(entry):
        return {
            "ok": True,
            "mode": "already-current",
            "state": read_cockpit_runtime_state(),
        }
    try:
        candidates = score_switch_candidates(entry)
    except RuntimeError as exc:
        state = read_cockpit_runtime_state()
        if cockpit_target_reached(entry):
            return {
                "ok": True,
                "mode": "already-current",
                "state": state,
                "note": str(exc),
            }
        return {
            "ok": False,
            "mode": "cockpit-gui",
            "reason": "no-switch-buttons",
            "error": str(exc),
            "state": state,
        }
    attempts: list[dict[str, Any]] = []
    deadline = time.time() + COCKPIT_UI_SWITCH_TIMEOUT_SECONDS

    for candidate in candidates:
        position = tuple(candidate.get("position") or [0, 0])
        click_switch_button(position)
        reached = False
        while time.time() < deadline:
            if cockpit_target_reached(entry):
                reached = True
                break
            time.sleep(COCKPIT_UI_POLL_SECONDS)
        attempts.append({
            "position": list(position),
            "score": candidate.get("score"),
            "markers": candidate.get("markers"),
            "markerCount": candidate.get("markerCount"),
            "matches": candidate.get("matches"),
            "reached": reached,
            "state": read_cockpit_runtime_state(),
        })
        if reached:
            return {
                "ok": True,
                "mode": "cockpit-gui",
                "position": list(position),
                "score": candidate.get("score"),
                "markers": candidate.get("markers"),
                "attempts": attempts,
                "state": attempts[-1]["state"],
            }
    if cockpit_target_reached(entry):
        return {
            "ok": True,
            "mode": "already-current",
            "attempts": attempts,
            "state": read_cockpit_runtime_state(),
        }
    return {
        "ok": False,
        "mode": "cockpit-gui",
        "reason": "target-not-reached",
        "attempts": attempts,
        "state": read_cockpit_runtime_state(),
    }


def switch_account_via_cockpit_state(entry: dict[str, Any]) -> dict[str, Any]:
    pointer_update = update_cockpit_current_pointer(entry)
    codex_auth = write_codex_auth_from_cockpit_source(entry)
    frontend = restart_cockpit_frontend()
    for _ in range(20):
        if cockpit_target_reached(entry):
            return {
                "ok": True,
                "mode": "cockpit-state-sync",
                "state": read_cockpit_runtime_state(),
                "pointerUpdate": pointer_update,
                "codexAuthMaterialized": codex_auth,
                "frontendRestart": frontend,
            }
        time.sleep(0.25)
    return {
        "ok": False,
        "mode": "cockpit-state-sync",
        "reason": "target-not-reached",
        "state": read_cockpit_runtime_state(),
        "pointerUpdate": pointer_update,
        "codexAuthMaterialized": codex_auth,
        "frontendRestart": frontend,
    }


def write_manual_hold(entry: dict[str, Any], hold_seconds: int) -> dict[str, Any]:
    now = int(time.time())
    payload = {
        "source": "cockpit-use",
        "createdAt": now,
        "holdSeconds": int(hold_seconds),
        "holdUntil": now + int(hold_seconds),
        "cockpitCodexId": entry.get("id"),
        "email": entry.get("email"),
        "accountId": entry.get("account_id"),
        "openclawName": entry.get("openclaw_name"),
    }
    save_json(MANUAL_HOLD_FILE, payload)
    return payload


def load_openclaw_meta() -> dict[str, Any]:
    return load_json(OPENCLAW_META_FILE)


def list_cockpit_accounts() -> tuple[list[dict[str, Any]], dict[str, Any]]:
    index = load_json(COCKPIT_INDEX_FILE)
    rows: list[dict[str, Any]] = []
    meta = load_openclaw_meta()
    bound_names = {
        (info or {}).get("cockpitCodexId"): name
        for name, info in sorted((meta.get("accounts") or {}).items())
        if (info or {}).get("cockpitCodexId")
    }
    current_account_id = index.get("current_account_id")
    for entry in index.get("accounts") or []:
        cockpit_id = entry.get("id")
        if not cockpit_id:
            continue
        account_file = COCKPIT_ACCOUNTS_DIR / f"{cockpit_id}.json"
        if not account_file.exists():
            continue
        full = load_json(account_file)
        rows.append({
            "id": cockpit_id,
            "email": full.get("email") or entry.get("email"),
            "account_id": full.get("account_id") or full.get("accountId"),
            "account_name": full.get("account_name"),
            "user_id": full.get("user_id"),
            "plan_type": full.get("plan_type") or entry.get("plan_type"),
            "created_at": full.get("created_at") or entry.get("created_at"),
            "last_used": full.get("last_used") or entry.get("last_used"),
            "path": str(account_file),
            "openclaw_name": bound_names.get(cockpit_id),
            "current": cockpit_id == current_account_id,
        })
    return rows, index


def find_matches(rows: list[dict[str, Any]], selector: str) -> list[dict[str, Any]]:
    selector = (selector or "").strip()
    if not selector:
        return []
    exact: list[dict[str, Any]] = []
    prefix: list[dict[str, Any]] = []
    for row in rows:
        cockpit_id = str(row.get("id") or "")
        short_id = cockpit_id.replace("codex_", "")
        account_id = str(row.get("account_id") or "")
        email = str(row.get("email") or "")
        openclaw_name = str(row.get("openclaw_name") or "")
        if selector in {cockpit_id, short_id, account_id, email, openclaw_name}:
            exact.append(row)
            continue
        if cockpit_id.startswith(selector) or short_id.startswith(selector) or account_id.startswith(selector):
            prefix.append(row)
    return exact or prefix


def resolve_selector(rows: list[dict[str, Any]], selector: str) -> dict[str, Any]:
    matches = find_matches(rows, selector)
    if not matches:
        raise SystemExit(f"❌ Cockpit Codex account not found: {selector}")
    if len(matches) > 1:
        choices = ", ".join(
            f"{row.get('id')}<{row.get('email')}>"
            + (f"=>{row.get('openclaw_name')}" if row.get("openclaw_name") else "")
            for row in matches
        )
        raise SystemExit(f"❌ Ambiguous selector {selector!r}: {choices}")
    return matches[0]


def run_sync(entry: dict[str, Any]) -> dict[str, Any]:
    cmd = [sys.executable, str(SYNC_SCRIPT), "--json"]
    if entry.get("openclaw_name"):
        cmd.extend(["--name", str(entry["openclaw_name"])])
    else:
        cmd.append("--no-create")
    proc = subprocess.run(cmd, capture_output=True, text=True)
    stdout = (proc.stdout or "").strip()
    stderr = (proc.stderr or "").strip()
    payload: dict[str, Any] | None = None
    if stdout:
        try:
            data = json.loads(stdout)
            if isinstance(data, dict):
                payload = data
        except Exception:
            payload = None
    return {
        "exitCode": int(proc.returncode),
        "stdout": stdout[:8000],
        "stderr": stderr[:8000],
        "payload": payload,
    }


def update_cockpit_current_pointer(entry: dict[str, Any]) -> dict[str, Any]:
    now = int(time.time())
    index = load_json(COCKPIT_INDEX_FILE)
    index["current_account_id"] = entry.get("id")
    accounts = index.get("accounts")
    if isinstance(accounts, list):
        for row in accounts:
            if isinstance(row, dict) and row.get("id") == entry.get("id"):
                row["last_used"] = now
    save_json(COCKPIT_INDEX_FILE, index)
    save_json(COCKPIT_CURRENT_FILE, {
        "email": entry.get("email"),
        "updated_at": now,
    })
    source_file = Path(str(entry["path"]))
    source_payload = load_json(source_file)
    if source_payload:
        source_payload["last_used"] = now
        save_json(source_file, source_payload)
    return {
        "currentAccountId": entry.get("id"),
        "updatedAt": now,
        "indexFile": str(COCKPIT_INDEX_FILE),
        "currentAccountFile": str(COCKPIT_CURRENT_FILE),
    }


def write_codex_auth_from_cockpit_source(entry: dict[str, Any]) -> dict[str, Any]:
    source_file = Path(str(entry["path"]))
    source_payload = load_json(source_file)
    tokens = dict(source_payload.get("tokens") or {})
    auth_payload = {
        "OPENAI_API_KEY": source_payload.get("OPENAI_API_KEY") or "",
        "last_refresh": utc_now_iso(),
        "tokens": {
            "access_token": tokens.get("access_token"),
            "id_token": tokens.get("id_token"),
            "refresh_token": tokens.get("refresh_token"),
            "account_id": source_payload.get("account_id") or tokens.get("account_id"),
        },
    }
    save_json(CODEX_AUTH_FILE, auth_payload)
    return {
        "path": str(CODEX_AUTH_FILE),
        "email": source_payload.get("email"),
        "accountId": source_payload.get("account_id"),
        "refreshTokenPrefix": str((tokens.get("refresh_token") or ""))[:12],
    }


def fetch_usage_for_entry(entry: dict[str, Any], timeout_sec: int = 20) -> dict[str, Any]:
    source_payload = load_json(Path(str(entry["path"])))
    tokens = source_payload.get("tokens") or {}
    access_token = tokens.get("access_token")
    account_id = source_payload.get("account_id")
    if not access_token:
        return {"ok": False, "reason": "missing-access-token"}
    headers = {
        "Authorization": f"Bearer {access_token}",
        "User-Agent": "CodexBar",
        "Accept": "application/json",
    }
    if account_id:
        headers["ChatGPT-Account-Id"] = str(account_id)
    req = urllib.request.Request(CODEX_USAGE_URL, headers=headers, method="GET")
    try:
        with urllib.request.urlopen(req, timeout=timeout_sec) as resp:
            raw = resp.read().decode("utf-8", errors="ignore")
            data = json.loads(raw) if raw.strip() else {}
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="ignore") if hasattr(exc, "read") else ""
        return {
            "ok": False,
            "reason": f"http-{exc.code}",
            "httpStatus": exc.code,
            "body": body[:1000],
        }
    except Exception as exc:
        return {"ok": False, "reason": f"usage-fetch-error:{type(exc).__name__}"}

    rate_limit = data.get("rate_limit") or {}
    primary_window = rate_limit.get("primary_window") or {}
    secondary_window = rate_limit.get("secondary_window") or {}
    primary_used = clamp_percent(primary_window.get("used_percent") or 0)
    secondary_used = clamp_percent(secondary_window.get("used_percent") or 0)
    result = {
        "ok": True,
        "fiveHourUsedPct": primary_used,
        "weeklyUsedPct": secondary_used,
        "fiveHourLeftPct": None if primary_used is None else round(100.0 - primary_used, 1),
        "weeklyLeftPct": None if secondary_used is None else round(100.0 - secondary_used, 1),
        "primaryResetAt": primary_window.get("reset_at"),
        "weeklyResetAt": secondary_window.get("reset_at"),
        "planType": data.get("plan_type"),
    }
    return result


def classify_runtime_failure(text: str) -> str:
    low = (text or "").lower()
    if "rate limit reached" in low or "usage limit" in low or "too many requests" in low:
        return "usage-limit"
    if "refresh_token_reused" in low:
        return "refresh-token-reused"
    if "oauth token refresh failed" in low:
        return "oauth-refresh-failed"
    if "re-authenticate" in low or "signing in again" in low:
        return "reauth-required"
    if "timed out" in low or "timeout" in low:
        return "runtime-timeout"
    if "fetch failed" in low:
        return "fetch-failed"
    return "runtime-error"


def verify_openclaw_runtime(name: str, timeout_sec: int) -> dict[str, Any]:
    openclaw_bin = resolve_openclaw_bin()
    if not openclaw_bin:
        return {"ok": False, "reason": "missing-openclaw-bin"}
    session_id = f"cockpit-scan-{name}-{int(time.time())}"
    def run_once() -> dict[str, Any]:
        try:
            proc = subprocess.run(
                [
                    openclaw_bin,
                    "agent",
                    "--agent",
                    PRIMARY_AGENT,
                    "--session-id",
                    session_id,
                    "--message",
                    "Reply with exactly LIVE_OK",
                    "--json",
                    "--timeout",
                    str(timeout_sec),
                ],
                capture_output=True,
                text=True,
                timeout=max(timeout_sec + 15, 30),
                check=False,
            )
        except subprocess.TimeoutExpired as exc:
            error_text = ((exc.stderr or "") if isinstance(exc.stderr, str) else "") or ((exc.stdout or "") if isinstance(exc.stdout, str) else "") or "runtime verify timed out"
            return {"ok": False, "reason": "runtime-timeout", "error": error_text[:1000]}
        stdout = (proc.stdout or "").strip()
        stderr = (proc.stderr or "").strip()
        payload = {}
        if stdout:
            try:
                payload = json.loads(stdout)
            except Exception:
                payload = {}
        result = payload.get("result") if isinstance(payload, dict) and isinstance(payload.get("result"), dict) else payload
        payloads = result.get("payloads") or [] if isinstance(result, dict) else []
        meta = result.get("meta") or payload.get("meta") or {} if isinstance(result, dict) else {}
        agent_meta = meta.get("agentMeta") or {}
        reply = payloads[0].get("text") if payloads and isinstance(payloads[0], dict) else None
        provider = agent_meta.get("provider")
        model = agent_meta.get("model")
        if reply == "LIVE_OK" and provider == "openai-codex":
            return {
                "ok": True,
                "reason": "runtime-ok",
                "provider": provider,
                "model": model,
                "reply": reply,
            }
        error_text = stderr or stdout or reply or "runtime verify failed"
        return {
            "ok": False,
            "reason": classify_runtime_failure(error_text),
            "provider": provider,
            "model": model,
            "reply": reply,
            "error": error_text[:1000],
        }

    first = run_once()
    if first.get("ok"):
        return first
    low = str(first.get("error") or "").lower()
    if "gateway closed" in low or "abnormal closure" in low:
        time.sleep(1.5)
        retry = run_once()
        retry["retriedAfterGatewayClosed"] = True
        return retry
    return first


def scan_sort_key(item: tuple[dict[str, Any], dict[str, Any]]) -> tuple[Any, ...]:
    entry, quota = item
    weekly_reset = quota.get("weeklyResetAt") or 10**18
    primary_reset = quota.get("primaryResetAt") or 10**18
    weekly_used = quota.get("weeklyUsedPct")
    five_hour_used = quota.get("fiveHourUsedPct")
    return (
        weekly_reset,
        primary_reset,
        weekly_used if weekly_used is not None else 101,
        five_hour_used if five_hour_used is not None else 101,
        str(entry.get("openclaw_name") or entry.get("id") or ""),
    )


def switch_account(
    entry: dict[str, Any],
    *,
    sync_openclaw: bool,
    hold_seconds: int,
    require_real_gui: bool = False,
) -> dict[str, Any]:
    if not COCKPIT_INDEX_FILE.exists():
        raise SystemExit("❌ Cockpit codex_accounts.json not found")
    source_file = Path(str(entry["path"]))
    if not source_file.exists():
        raise SystemExit(f"❌ Cockpit account file missing: {source_file}")

    manual_hold = write_manual_hold(entry, hold_seconds) if int(hold_seconds) > 0 else None
    gui_switch = switch_account_via_cockpit_gui(entry)
    if not gui_switch.get("ok") and gui_switch.get("reason") not in {"no-switch-buttons", "target-not-reached"}:
        raise SystemExit(
            "❌ Cockpit GUI real switch failed: "
            + json.dumps(gui_switch, ensure_ascii=False)
        )
    pointer_update = None
    codex_auth = None
    state_switch = None
    active_switch = gui_switch
    if gui_switch.get("ok"):
        pointer_update = update_cockpit_current_pointer(entry)
        codex_auth = write_codex_auth_from_cockpit_source(entry)
    else:
        state_switch = switch_account_via_cockpit_state(entry)
        active_switch = state_switch
        pointer_update = state_switch.get("pointerUpdate")
        codex_auth = state_switch.get("codexAuthMaterialized")
        if require_real_gui and not state_switch.get("ok"):
            return {
                "ok": False,
                "cockpitCodexId": entry.get("id"),
                "email": entry.get("email"),
                "accountId": entry.get("account_id"),
                "openclawName": entry.get("openclaw_name"),
                "manualHold": manual_hold,
                "realSwitch": gui_switch,
                "stateSwitch": state_switch,
                "message": "Cockpit target account was not reached through GUI or state-backed switch",
            }

    sync_result = run_sync(entry) if sync_openclaw else None
    result = {
        "ok": bool(active_switch.get("ok")),
        "cockpitCodexId": entry.get("id"),
        "email": entry.get("email"),
        "accountId": entry.get("account_id"),
        "openclawName": entry.get("openclaw_name"),
        "codexAuthFile": str(CODEX_AUTH_FILE),
        "cockpitCurrentAccountFile": str(COCKPIT_CURRENT_FILE),
        "sourceFile": str(source_file),
        "syncedOpenClaw": bool(sync_openclaw),
        "manualHold": manual_hold,
        "realSwitch": gui_switch,
        "stateSwitch": state_switch,
        "pointerUpdate": pointer_update,
        "codexAuthMaterialized": codex_auth,
    }
    if sync_result is not None:
        result["openclawSync"] = sync_result
    return result


def cmd_list(json_mode: bool) -> int:
    rows, index = list_cockpit_accounts()
    payload = {
        "native": cockpit_native_capabilities(),
        "currentAccountId": index.get("current_account_id"),
        "accounts": rows,
    }
    if json_mode:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return 0
    if not rows:
        print("(no Cockpit Codex accounts found)")
        return 0
    for row in rows:
        mark = "CURRENT" if row.get("current") else ""
        bound = row.get("openclaw_name") or "-"
        print(
            f"- {row.get('id')} | {row.get('email') or 'unknown'} | "
            f"accountId={row.get('account_id') or 'unknown'} | openclaw={bound} {mark}".rstrip()
        )
    return 0


def cmd_use(selector: str, json_mode: bool, sync_openclaw: bool, hold_seconds: int) -> int:
    rows, _ = list_cockpit_accounts()
    entry = resolve_selector(rows, selector)
    result = switch_account(entry, sync_openclaw=sync_openclaw, hold_seconds=hold_seconds)
    if json_mode:
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    print(
        f"✅ Switched Cockpit Codex account to {result['cockpitCodexId']} "
        f"({result.get('email') or 'unknown'})"
    )
    if sync_openclaw:
        payload = ((result.get("openclawSync") or {}).get("payload") or {})
        message = payload.get("message") or (result.get("openclawSync") or {}).get("stderr")
        if message:
            print(message)
    return 0


def cmd_scan_switch(json_mode: bool, hold_seconds: int, verify_timeout: int) -> int:
    clear_manual_hold()
    rows, index = list_cockpit_accounts()
    candidates: list[tuple[dict[str, Any], dict[str, Any]]] = []
    skipped: list[dict[str, Any]] = []
    for entry in rows:
        if not entry.get("openclaw_name"):
            skipped.append({
                "name": None,
                "cockpitCodexId": entry.get("id"),
                "reason": "missing-openclaw-name",
            })
            continue
        quota = fetch_usage_for_entry(entry)
        if not quota.get("ok"):
            skipped.append({
                "name": entry.get("openclaw_name"),
                "cockpitCodexId": entry.get("id"),
                "reason": quota.get("reason"),
            })
            continue
        if (quota.get("fiveHourLeftPct") or 0) <= 0 or (quota.get("weeklyLeftPct") or 0) <= 0:
            skipped.append({
                "name": entry.get("openclaw_name"),
                "cockpitCodexId": entry.get("id"),
                "reason": "no-capacity",
                "quota": quota,
            })
            continue
        candidates.append((entry, quota))

    candidates.sort(key=scan_sort_key)
    attempts: list[dict[str, Any]] = []
    for entry, quota in candidates:
        switch_result = switch_account(entry, sync_openclaw=True, hold_seconds=0, require_real_gui=False)
        if not switch_result.get("ok"):
            attempts.append({
                "name": entry.get("openclaw_name"),
                "cockpitCodexId": entry.get("id"),
                "email": entry.get("email"),
                "accountId": entry.get("account_id"),
                "quota": quota,
                "switch": switch_result,
                "liveVerify": {
                    "ok": False,
                    "reason": "cockpit-gui-not-reached",
                    "error": switch_result.get("message"),
                },
            })
            continue
        verify = verify_openclaw_runtime(str(entry["openclaw_name"]), verify_timeout)
        attempt = {
            "name": entry.get("openclaw_name"),
            "cockpitCodexId": entry.get("id"),
            "email": entry.get("email"),
            "accountId": entry.get("account_id"),
            "quota": quota,
            "switch": switch_result,
            "liveVerify": verify,
        }
        attempts.append(attempt)
        if verify.get("ok"):
            manual_hold = write_manual_hold(entry, hold_seconds) if int(hold_seconds) > 0 else None
            result = {
                "ok": True,
                "mode": "account",
                "activeAccount": entry.get("openclaw_name"),
                "cockpitCodexId": entry.get("id"),
                "email": entry.get("email"),
                "accountId": entry.get("account_id"),
                "quota": quota,
                "switch": switch_result,
                "liveVerify": verify,
                "manualHold": manual_hold,
                "skipped": skipped,
                "attempts": attempts,
                "message": f"Selected {entry.get('openclaw_name')} after Cockpit-source scan and live OpenClaw verification",
            }
            if json_mode:
                print(json.dumps(result, ensure_ascii=False, indent=2))
            else:
                print(result["message"])
            return 0

    result = {
        "ok": False,
        "mode": "no-eligible-account",
        "skipped": skipped,
        "attempts": attempts,
        "message": "No Cockpit-managed account passed both live-capacity screening and real OpenClaw runtime verification",
    }
    if json_mode:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        print(result["message"], file=sys.stderr)
    return 1


def main() -> int:
    parser = argparse.ArgumentParser(description="Local CLI for Cockpit Codex account inventory and switching")
    sub = parser.add_subparsers(dest="cmd")

    p = sub.add_parser("list")
    p.add_argument("--json", action="store_true")

    p = sub.add_parser("use")
    p.add_argument("selector")
    p.add_argument("--json", action="store_true")
    p.add_argument("--no-sync-openclaw", action="store_true")
    p.add_argument("--hold-seconds", type=int, default=int(os.environ.get("YITU_OPENAI_MANUAL_HOLD_SECONDS", "60")))

    p = sub.add_parser("scan-switch")
    p.add_argument("--json", action="store_true")
    p.add_argument("--hold-seconds", type=int, default=int(os.environ.get("YITU_OPENAI_MANUAL_HOLD_SECONDS", "60")))
    p.add_argument("--verify-timeout", type=int, default=SCAN_VERIFY_TIMEOUT_SECONDS)

    args = parser.parse_args()
    if args.cmd == "list" or not args.cmd:
        return cmd_list(json_mode=bool(getattr(args, "json", False)))
    if args.cmd == "use":
        return cmd_use(
            str(args.selector),
            json_mode=bool(getattr(args, "json", False)),
            sync_openclaw=not bool(getattr(args, "no_sync_openclaw", False)),
            hold_seconds=int(getattr(args, "hold_seconds", 60)),
        )
    if args.cmd == "scan-switch":
        return cmd_scan_switch(
            json_mode=bool(getattr(args, "json", False)),
            hold_seconds=int(getattr(args, "hold_seconds", 60)),
            verify_timeout=int(getattr(args, "verify_timeout", SCAN_VERIFY_TIMEOUT_SECONDS)),
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
