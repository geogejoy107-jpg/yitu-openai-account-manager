#!/usr/bin/env python3
from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from yitu_skill_config import build_settings

SETTINGS = build_settings(__file__)
PATHS = SETTINGS["paths"]
OPENCLAW_CFG = SETTINGS["openclaw"]

WORKSPACE = Path(SETTINGS["workspace_dir"])
OPENCLAW_SCRIPT = Path(SETTINGS["scripts"]["multi_account"])
CODEX_HOME = Path(os.environ.get("CODEX_HOME", PATHS["codex_home"])).expanduser()
CODEX_AUTH_FILE = Path(os.environ.get("CODEX_AUTH_FILE", str(CODEX_HOME / "auth.json"))).expanduser()
OPENCLAW_META_FILE = Path.home() / ".openclaw/openai-codex-accounts/accounts.json"
OPENCLAW_SNAPSHOT_DIR = Path.home() / ".openclaw/openai-codex-accounts/profiles"
STATE_DIR = Path(
    os.environ.get("YITU_CODEX_OPENCLAW_SYNC_STATE_DIR", PATHS["state_dir"])
).expanduser()
SIGNATURE_FILE = STATE_DIR / "yitu-codex-openclaw-sync.state"
COCKPIT_SIGNATURE_FILE = STATE_DIR / "yitu-cockpit-inventory-sync.state"
STATUS_FILE = STATE_DIR / "yitu-codex-openclaw-sync-status.json"
COCKPIT_LEGACY_HOME = Path(PATHS["cockpit_legacy_home"])
COCKPIT_RUNTIME_HOME = Path(PATHS["cockpit_runtime_home"])
COCKPIT_INDEX_FILE = COCKPIT_LEGACY_HOME / "codex_accounts.json"
COCKPIT_ACCOUNTS_DIR = COCKPIT_LEGACY_HOME / "codex_accounts"
COCKPIT_CURRENT_FILE = COCKPIT_RUNTIME_HOME / "current_account.json"
COCKPIT_RUNTIME_CONFIG = COCKPIT_RUNTIME_HOME / "config.json"
COCKPIT_RUNTIME_ACCOUNTS_FILE = COCKPIT_RUNTIME_HOME / "accounts.json"
COCKPIT_RUNTIME_CODEX_INSTANCES = COCKPIT_RUNTIME_HOME / "codex_instances.json"
PRIMARY_AGENT = os.environ.get("OPENCLAW_PRIMARY_AGENT", str(OPENCLAW_CFG.get("primary_agent", "main")))
OPENCLAW_GATEWAY_LABEL = os.environ.get("OPENCLAW_GATEWAY_LAUNCHD_LABEL", str(OPENCLAW_CFG.get("gateway_label", "ai.openclaw.gateway")))
UUID_LIKE_RE = re.compile(r"^[0-9a-fA-F-]{36}\.jsonl$")


def cockpit_inventory_files() -> list[Path]:
    files: list[Path] = []
    for candidate in (
        COCKPIT_INDEX_FILE,
        COCKPIT_RUNTIME_CONFIG,
        COCKPIT_RUNTIME_ACCOUNTS_FILE,
        COCKPIT_RUNTIME_CODEX_INSTANCES,
        COCKPIT_CURRENT_FILE,
    ):
        if candidate.exists():
            files.append(candidate)
    if COCKPIT_ACCOUNTS_DIR.exists():
        files.extend(sorted(COCKPIT_ACCOUNTS_DIR.glob("codex_*.json")))
    return files


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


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
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2))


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


def read_codex_identity(path: Path) -> dict[str, Any]:
    source = load_json(path)
    tokens = source.get("tokens") or {}
    id_payload = decode_jwt_payload(tokens.get("id_token"))
    access_payload = decode_jwt_payload(tokens.get("access_token"))
    return {
        "email": id_payload.get("email") or access_payload.get("email") or source.get("email"),
        "accountId": tokens.get("account_id") or source.get("account_id") or source.get("accountId"),
        "lastRefresh": source.get("last_refresh"),
        "path": str(path),
    }


def compute_signature(path: Path) -> tuple[str, int]:
    raw = path.read_bytes()
    sha = hashlib.sha256(raw).hexdigest()
    mtime = int(path.stat().st_mtime)
    return sha, mtime


def compute_inventory_signature() -> tuple[str | None, int | None]:
    files = cockpit_inventory_files()
    if not files:
        return None, None
    hasher = hashlib.sha256()
    latest_mtime = 0
    for path in files:
        latest_mtime = max(latest_mtime, int(path.stat().st_mtime))
        hasher.update(str(path).encode("utf-8"))
        hasher.update(path.read_bytes())
    return hasher.hexdigest(), latest_mtime


def load_previous_status() -> dict[str, Any]:
    return load_json(STATUS_FILE)


def same_synced_identity(previous: dict[str, Any], name: str | None, account_id: str | None) -> bool:
    last = previous.get("lastSyncedAccount") or {}
    prev_name = last.get("name")
    prev_account_id = last.get("accountId")
    return bool(name and account_id and prev_name == name and prev_account_id == account_id)


def write_status(
    *,
    result: str,
    message: str,
    codex_current: dict[str, Any],
    watch_mode: bool,
    signature_sha: str | None,
    signature_mtime: int | None,
    cockpit_summary: dict[str, Any] | None = None,
    synced_account: dict[str, Any] | None = None,
    last_success_at: str | None = None,
) -> dict[str, Any]:
    previous = load_previous_status()
    payload = {
        "service": "com.yitu.codex-openclaw-sync",
        "source": "codex-auth-json",
        "sourceFile": str(CODEX_AUTH_FILE),
        "watchMode": bool(watch_mode),
        "lastAttemptAt": now_iso(),
        "lastResult": result,
        "lastMessage": message,
        "lastSuccessAt": last_success_at or previous.get("lastSuccessAt"),
        "codexCurrent": codex_current,
    }
    if signature_sha is not None:
        payload["authSignature"] = {
            "sha256": signature_sha,
            "sha256Short": signature_sha[:12],
            "mtime": signature_mtime,
        }
    if cockpit_summary is not None:
        payload["cockpitInventory"] = cockpit_summary
    elif isinstance(previous.get("cockpitInventory"), dict):
        payload["cockpitInventory"] = previous["cockpitInventory"]
    if synced_account:
        payload["lastSyncedAccount"] = synced_account
    elif isinstance(previous.get("lastSyncedAccount"), dict):
        payload["lastSyncedAccount"] = previous["lastSyncedAccount"]
    save_json(STATUS_FILE, payload)
    return payload


def mark_processed(signature_sha: str, signature_mtime: int) -> None:
    SIGNATURE_FILE.parent.mkdir(parents=True, exist_ok=True)
    SIGNATURE_FILE.write_text(f"{signature_mtime}:{signature_sha}\n")


def current_processed() -> str:
    if not SIGNATURE_FILE.exists():
        return ""
    return SIGNATURE_FILE.read_text().strip()


def mark_cockpit_processed(signature_sha: str, signature_mtime: int) -> None:
    COCKPIT_SIGNATURE_FILE.parent.mkdir(parents=True, exist_ok=True)
    COCKPIT_SIGNATURE_FILE.write_text(f"{signature_mtime}:{signature_sha}\n")


def current_cockpit_processed() -> str:
    if not COCKPIT_SIGNATURE_FILE.exists():
        return ""
    return COCKPIT_SIGNATURE_FILE.read_text().strip()


def parse_args() -> tuple[argparse.Namespace, list[str]]:
    parser = argparse.ArgumentParser(description="Sync Codex CLI auth into OpenClaw and record sync state")
    parser.add_argument("--watch-mode", action="store_true", help="Skip unchanged auth files and downgrade handled failures to success")
    args, forward = parser.parse_known_args()
    return args, forward


def sanitize_name_part(text: str | None) -> str:
    raw = (text or "account").split("@", 1)[0].lower()
    raw = re.sub(r"[^a-z0-9]+", "-", raw)
    raw = raw.strip("-")
    return raw or "account"


def load_openclaw_meta() -> dict[str, Any]:
    return load_json(OPENCLAW_META_FILE)


def save_openclaw_meta(meta: dict[str, Any]) -> None:
    save_json(OPENCLAW_META_FILE, meta)


def persist_codex_saved_auth(name: str) -> dict[str, Any] | None:
    if not name or not CODEX_AUTH_FILE.exists():
        return None
    CODEX_HOME.joinpath("accounts").mkdir(parents=True, exist_ok=True)
    snapshot_name = f"openclaw-{re.sub(r'[^a-z0-9]+', '-', name.lower()).strip('-') or 'account'}.json"
    target = CODEX_HOME / "accounts" / snapshot_name
    shutil.copy2(CODEX_AUTH_FILE, target)

    meta = load_openclaw_meta()
    accounts = meta.setdefault("accounts", {})
    info = dict(accounts.get(name) or {})
    info["codexSavedPath"] = str(target)
    info["codexSavedName"] = target.stem
    info["codexSavedCapturedAt"] = now_iso()
    accounts[name] = info
    save_openclaw_meta(meta)
    return {
        "path": str(target),
        "name": target.stem,
    }


def persist_openclaw_snapshot_as_codex_saved(name: str) -> dict[str, Any] | None:
    if not name:
        return None
    snapshot_path = OPENCLAW_SNAPSHOT_DIR / f"{name}.json"
    if not snapshot_path.exists():
        return None
    snapshot = load_json(snapshot_path)
    access = snapshot.get("access")
    refresh = snapshot.get("refresh")
    id_token = snapshot.get("id_token")
    account_id = snapshot.get("accountId")
    if not access or not refresh or not id_token or not account_id:
        return None

    id_payload = decode_jwt_payload(id_token)
    email = id_payload.get("email")
    codex_auth = {
        "email": email,
        "account_id": account_id,
        "accountId": account_id,
        "last_refresh": now_iso(),
        "tokens": {
            "access_token": access,
            "refresh_token": refresh,
            "id_token": id_token,
            "account_id": account_id,
        },
    }
    CODEX_HOME.joinpath("accounts").mkdir(parents=True, exist_ok=True)
    target = CODEX_HOME / "accounts" / f"openclaw-{re.sub(r'[^a-z0-9]+', '-', name.lower()).strip('-') or 'account'}.json"
    save_json(target, codex_auth)

    meta = load_openclaw_meta()
    accounts = meta.setdefault("accounts", {})
    info = dict(accounts.get(name) or {})
    info["codexSavedPath"] = str(target)
    info["codexSavedName"] = target.stem
    info["codexSavedCapturedAt"] = now_iso()
    accounts[name] = info
    save_openclaw_meta(meta)
    return {
        "path": str(target),
        "name": target.stem,
        "source": str(snapshot_path),
    }


def sync_cockpit_current_pointer(name: str | None) -> dict[str, Any] | None:
    if not name:
        return None
    meta = load_openclaw_meta()
    info = ((meta.get("accounts") or {}).get(name)) or {}
    cockpit_id = info.get("cockpitCodexId")
    email = info.get("cockpitEmail") or info.get("email")
    if not cockpit_id:
        return None

    updated = {
        "cockpitCodexId": cockpit_id,
        "email": email,
    }
    if COCKPIT_INDEX_FILE.exists():
        index = load_json(COCKPIT_INDEX_FILE)
        if index:
            index["current_account_id"] = cockpit_id
            now_ts = int(datetime.now(timezone.utc).timestamp())
            accounts = index.get("accounts")
            if isinstance(accounts, list):
                for row in accounts:
                    if isinstance(row, dict) and row.get("id") == cockpit_id:
                        row["last_used"] = now_ts
                        break
            save_json(COCKPIT_INDEX_FILE, index)
            updated["currentAccountId"] = index.get("current_account_id")
    if email:
        save_json(COCKPIT_CURRENT_FILE, {
            "email": email,
            "updated_at": int(datetime.now(timezone.utc).timestamp()),
        })
        updated["cockpitCurrentAccountFile"] = str(COCKPIT_CURRENT_FILE)
    return updated


def exact_meta_match_name(meta: dict[str, Any], email: str | None, account_id: str | None) -> str | None:
    for name, info in sorted((meta.get("accounts") or {}).items()):
        candidate_email = (info or {}).get("email")
        candidate_account_id = (info or {}).get("accountId")
        if email and candidate_email == email and account_id and candidate_account_id == account_id:
            return name
    return None


def canonical_manual_name_for_email(
    meta: dict[str, Any],
    cockpit_entry: dict[str, Any],
    cockpit_accounts: list[dict[str, Any]],
) -> str | None:
    email = cockpit_entry.get("email")
    if not email:
        return None
    manual_candidates = [
        name
        for name, info in sorted((meta.get("accounts") or {}).items())
        if (info or {}).get("email") == email and not str(name).startswith("cp-")
    ]
    if len(manual_candidates) != 1:
        return None
    same_email_accounts = sorted(
        [row for row in cockpit_accounts if row.get("email") == email],
        key=lambda row: (int(row.get("created_at") or 0), str(row.get("id") or "")),
    )
    if not same_email_accounts:
        return None
    if same_email_accounts[0].get("id") != cockpit_entry.get("id"):
        return None
    return manual_candidates[0]


def derive_auto_name(cockpit_entry: dict[str, Any], meta: dict[str, Any]) -> str:
    base = sanitize_name_part(cockpit_entry.get("email"))
    account_id = (cockpit_entry.get("account_id") or "").replace("-", "")[:8]
    cockpit_id = (cockpit_entry.get("id") or "").replace("codex_", "")[:8]
    suffix = account_id or cockpit_id or "acct"
    candidate = f"cp-{base}-{suffix}"
    taken = set((meta.get("accounts") or {}).keys())
    if candidate not in taken:
        return candidate
    index = 2
    while f"{candidate}-{index}" in taken:
        index += 1
    return f"{candidate}-{index}"


def list_cockpit_accounts() -> tuple[list[dict[str, Any]], dict[str, Any]]:
    index = load_json(COCKPIT_INDEX_FILE)
    rows: list[dict[str, Any]] = []
    if not COCKPIT_ACCOUNTS_DIR.exists():
        return rows, index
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
            "user_id": full.get("user_id"),
            "plan_type": full.get("plan_type") or entry.get("plan_type"),
            "created_at": full.get("created_at") or entry.get("created_at"),
            "last_used": full.get("last_used") or entry.get("last_used"),
            "path": str(account_file),
        })
    return rows, index


def run_openclaw_command(args: list[str]) -> tuple[int, str, str]:
    proc = subprocess.run([sys.executable, str(OPENCLAW_SCRIPT), *args], capture_output=True, text=True)
    return proc.returncode, proc.stdout.strip(), proc.stderr.strip()


def record_cockpit_binding(name: str, cockpit_entry: dict[str, Any]) -> None:
    meta = load_openclaw_meta()
    info = ((meta.get("accounts") or {}).get(name)) or {}
    if not info:
        snapshot = Path.home() / f".openclaw/openai-codex-accounts/profiles/{name}.json"
        profile = load_json(snapshot)
        payload = decode_jwt_payload(profile.get("id_token")) if profile else {}
        info = {
            "email": payload.get("email"),
            "accountId": profile.get("accountId") if profile else None,
            "expires": profile.get("expires") if profile else None,
            "snapshot": str(snapshot),
        }
    info.update({
        "managedBy": "cockpit-sync",
        "cockpitSource": "cockpit-tools",
        "cockpitCodexId": cockpit_entry.get("id"),
        "cockpitEmail": cockpit_entry.get("email"),
        "cockpitAccountId": cockpit_entry.get("account_id"),
        "cockpitUserId": cockpit_entry.get("user_id"),
        "cockpitAccountFile": cockpit_entry.get("path"),
        "cockpitCreatedAt": cockpit_entry.get("created_at"),
        "cockpitLastUsed": cockpit_entry.get("last_used"),
        "authSourceKind": "cockpit",
        "authSourcePath": cockpit_entry.get("path"),
        "authCachePath": str(Path.home() / f".openclaw/openai-codex-accounts/profiles/{name}.json"),
        "authCacheDerived": True,
    })
    meta.setdefault("accounts", {})[name] = info
    save_openclaw_meta(meta)


def reconcile_cockpit_inventory() -> dict[str, Any]:
    if not COCKPIT_INDEX_FILE.exists():
        runtime_cfg = load_json(COCKPIT_RUNTIME_CONFIG)
        return {
            "available": False,
            "nativeConfigPresent": bool(runtime_cfg),
            "nativeCodexAutoSwitchEnabled": bool(runtime_cfg.get("codex_auto_switch_enabled")),
            "nativeOpenClawOverwriteOnSwitch": bool(runtime_cfg.get("openclaw_auth_overwrite_on_switch")),
            "totalAccounts": 0,
            "currentAccountId": None,
            "imported": [],
            "pruned": [],
            "deferredPrune": [],
        }

    accounts, index = list_cockpit_accounts()
    meta = load_openclaw_meta()
    imported: list[dict[str, Any]] = []

    for cockpit_entry in accounts:
        canonical_name = canonical_manual_name_for_email(meta, cockpit_entry, accounts)
        existing_by_source = None
        for name, info in sorted((meta.get("accounts") or {}).items()):
            if (info or {}).get("cockpitCodexId") == cockpit_entry.get("id"):
                existing_by_source = name
                break
        exact_name = exact_meta_match_name(meta, cockpit_entry.get("email"), cockpit_entry.get("account_id"))
        target_name = (
            canonical_name
            or (
                existing_by_source
                if existing_by_source and (str(existing_by_source).startswith("cp-") or existing_by_source == exact_name)
                else None
            )
            or exact_name
            or derive_auto_name(cockpit_entry, meta)
        )
        rc, stdout, stderr = run_openclaw_command([
            "import-codex",
            "--source-file",
            cockpit_entry["path"],
            "--name",
            target_name,
            "--no-activate",
            "--json",
        ])
        if rc != 0:
            raise RuntimeError(stderr or stdout or f"failed to import cockpit account {cockpit_entry['id']}")
        data = json.loads(stdout) if stdout else {}
        imported_name = data.get("name") or target_name
        record_cockpit_binding(imported_name, cockpit_entry)
        meta = load_openclaw_meta()
        imported_info = ((meta.get("accounts") or {}).get(imported_name)) or {}
        if not imported_info.get("codexSavedPath"):
            persist_openclaw_snapshot_as_codex_saved(imported_name)
        meta = load_openclaw_meta()
        imported.append({
            "cockpitCodexId": cockpit_entry.get("id"),
            "name": imported_name,
            "email": cockpit_entry.get("email"),
            "accountId": cockpit_entry.get("account_id"),
            "action": data.get("action"),
        })

    meta = load_openclaw_meta()
    active = meta.get("active")
    known_cockpit_ids = {entry.get("id") for entry in accounts if entry.get("id")}
    target_names_by_cockpit_id = {
        row.get("cockpitCodexId"): row.get("name")
        for row in imported
        if row.get("cockpitCodexId") and row.get("name")
    }
    stale_names: list[str] = []
    deferred_prune: list[str] = []
    for name, info in sorted((meta.get("accounts") or {}).items()):
        cockpit_id = (info or {}).get("cockpitCodexId")
        if not cockpit_id:
            continue
        target_name = target_names_by_cockpit_id.get(cockpit_id)
        if target_name and name != target_name:
            if name == active:
                deferred_prune.append(name)
                continue
            stale_names.append(name)
            continue
        if cockpit_id in known_cockpit_ids:
            continue
        if name == active:
            deferred_prune.append(name)
            continue
        stale_names.append(name)

    pruned: list[str] = []
    if stale_names:
        rc, stdout, stderr = run_openclaw_command(["delete", *stale_names])
        if rc != 0:
            raise RuntimeError(stderr or stdout or "failed to prune stale cockpit accounts")
        try:
            data = json.loads(stdout)
            pruned = list(data.get("removed") or [])
        except Exception:
            pruned = stale_names

    return {
        "available": True,
        "nativeConfigPresent": bool(load_json(COCKPIT_RUNTIME_CONFIG)),
        "nativeCodexAutoSwitchEnabled": bool(load_json(COCKPIT_RUNTIME_CONFIG).get("codex_auto_switch_enabled")),
        "nativeOpenClawOverwriteOnSwitch": bool(load_json(COCKPIT_RUNTIME_CONFIG).get("openclaw_auth_overwrite_on_switch")),
        "totalAccounts": len(accounts),
        "currentAccountId": index.get("current_account_id"),
        "imported": imported,
        "pruned": pruned,
        "deferredPrune": deferred_prune,
        "knownCockpitIds": sorted(known_cockpit_ids),
    }


def run_import(forward_args: list[str]) -> tuple[int, str, str]:
    user_json = "--json" in forward_args
    base_args = [arg for arg in forward_args if arg != "--json"]
    rc, stdout, stderr = run_openclaw_command(["import-codex", "--from-current", *base_args, "--json"])
    if user_json:
        return rc, stdout, stderr
    return rc, stdout, stderr


def session_store_path_for_agent(agent_id: str) -> Path:
    return Path.home() / f".openclaw/agents/{agent_id}/sessions/sessions.json"


def session_dir_for_agent(agent_id: str) -> Path:
    return Path.home() / f".openclaw/agents/{agent_id}/sessions"


def clear_primary_session_pointer(agent_id: str) -> dict[str, Any]:
    session_store = session_store_path_for_agent(agent_id)
    if not session_store.exists():
        return {"ok": True, "removed": [], "path": str(session_store), "reason": "missing-session-store"}
    try:
        obj = json.loads(session_store.read_text())
    except Exception as exc:
        return {"ok": False, "removed": [], "path": str(session_store), "reason": f"read-failed:{exc}"}
    removed: list[str] = []
    for key in (
        f"agent:{agent_id}:{agent_id}",
        f"session:agent:{agent_id}:{agent_id}",
    ):
        if key in obj:
            obj.pop(key, None)
            removed.append(key)
    if removed:
        session_store.write_text(json.dumps(obj, ensure_ascii=False), encoding="utf-8")
    return {"ok": True, "removed": removed, "path": str(session_store)}


def parse_iso_to_epoch_ms(text: str | None) -> int | None:
    if not text:
        return None
    try:
        return int(datetime.fromisoformat(text.replace("Z", "+00:00")).timestamp() * 1000)
    except Exception:
        return None


def build_session_alias_entry_from_transcript(transcript: Path) -> dict[str, Any] | None:
    session_id = transcript.stem
    if not UUID_LIKE_RE.match(transcript.name):
        return None
    provider = None
    model = None
    thinking = None
    updated_at = int(transcript.stat().st_mtime * 1000)
    input_tokens = None
    output_tokens = None
    cache_read = None
    cache_write = None
    total_tokens = None
    had_successful_assistant = False
    had_error_assistant = False
    try:
        lines = transcript.read_text(errors="ignore").splitlines()
    except Exception:
        return None
    for raw in lines:
        try:
            event = json.loads(raw)
        except Exception:
            continue
        ts = parse_iso_to_epoch_ms(event.get("timestamp"))
        if ts:
            updated_at = max(updated_at, ts)
        if event.get("type") == "model_change":
            provider = event.get("provider") or provider
            model = event.get("modelId") or model
        elif event.get("type") == "thinking_level_change":
            thinking = event.get("thinkingLevel") or thinking
        msg = event.get("message") or {}
        if msg.get("role") == "assistant":
            provider = msg.get("provider") or provider
            model = msg.get("model") or model
            if msg.get("stopReason") == "error" or msg.get("errorMessage"):
                had_error_assistant = True
            else:
                had_successful_assistant = True
            usage = msg.get("usage") or {}
            input_tokens = usage.get("input", input_tokens)
            output_tokens = usage.get("output", output_tokens)
            cache_read = usage.get("cacheRead", cache_read)
            cache_write = usage.get("cacheWrite", cache_write)
            total_tokens = usage.get("totalTokens", total_tokens)
    entry = {
        "sessionId": session_id,
        "updatedAt": updated_at,
        "sessionFile": str(transcript),
        "systemSent": True,
        "abortedLastRun": False,
        "label": "main",
    }
    if provider:
        entry["modelProvider"] = provider
    if model:
        entry["model"] = model
    if thinking:
        entry["thinkingLevel"] = thinking
    if isinstance(input_tokens, int):
        entry["inputTokens"] = input_tokens
    if isinstance(output_tokens, int):
        entry["outputTokens"] = output_tokens
    if isinstance(cache_read, int):
        entry["cacheRead"] = cache_read
    if isinstance(cache_write, int):
        entry["cacheWrite"] = cache_write
    if isinstance(total_tokens, int):
        entry["totalTokens"] = total_tokens
        entry["totalTokensFresh"] = True
    entry["_aliasCandidate"] = {
        "successful": had_successful_assistant,
        "error": had_error_assistant,
        "mtimeMs": int(transcript.stat().st_mtime * 1000),
    }
    return entry


def restore_primary_session_pointer(agent_id: str, *, max_age_seconds: int = 900) -> dict[str, Any]:
    session_store = session_store_path_for_agent(agent_id)
    session_dir = session_dir_for_agent(agent_id)
    if not session_store.exists() or not session_dir.exists():
        return {"ok": False, "reason": "missing-session-store-or-dir", "path": str(session_store)}
    try:
        store = json.loads(session_store.read_text())
    except Exception as exc:
        return {"ok": False, "reason": f"read-failed:{exc}", "path": str(session_store)}
    alias_key = f"agent:{agent_id}:{agent_id}"
    alias_value = store.get(alias_key)
    if isinstance(alias_value, dict) and alias_value.get("sessionId"):
        return {
            "ok": True,
            "key": alias_key,
            "sessionId": alias_value.get("sessionId"),
            "path": str(session_store),
            "reason": "alias-already-present",
        }
    indexed_ids = {
        str(value.get("sessionId"))
        for value in store.values()
        if isinstance(value, dict) and value.get("sessionId")
    }
    cutoff = datetime.now(timezone.utc).timestamp() - max_age_seconds
    candidates = []
    for key, value in store.items():
        if not isinstance(value, dict):
            continue
        session_id = value.get("sessionId")
        updated_at = value.get("updatedAt")
        if not session_id or not updated_at:
            continue
        try:
            updated_at_ms = int(updated_at)
        except Exception:
            continue
        if updated_at_ms / 1000.0 < cutoff:
            continue
        key_str = str(key)
        if key_str == alias_key:
            continue
        if ":cron:" in key_str or key_str.startswith("agent:main-probe:"):
            continue
        model = value.get("model") or value.get("modelId")
        provider = value.get("modelProvider") or value.get("provider")
        if model:
            value["model"] = model
        if provider:
            value["modelProvider"] = provider
        candidates.append(
            (
                None,
                dict(value),
                {
                    "successful": True,
                    "error": False,
                    "mtimeMs": updated_at_ms,
                },
            )
        )
    for transcript in session_dir.glob("*.jsonl"):
        if not UUID_LIKE_RE.match(transcript.name):
            continue
        if transcript.stem in indexed_ids:
            continue
        if transcript.stat().st_mtime < cutoff:
            continue
        entry = build_session_alias_entry_from_transcript(transcript)
        if not entry:
            continue
        meta = entry.pop("_aliasCandidate", {})
        candidates.append((transcript, entry, meta))
    if not candidates:
        return {"ok": False, "reason": "no-fresh-unindexed-session", "path": str(session_store)}
    transcript, entry, meta = max(
        candidates,
        key=lambda item: (
            1 if item[2].get("successful") else 0,
            0 if item[2].get("error") else 1,
            int(item[2].get("mtimeMs") or 0),
        ),
    )
    key = alias_key
    store[key] = entry
    session_store.write_text(json.dumps(store, ensure_ascii=False), encoding="utf-8")
    return {
        "ok": True,
        "key": key,
        "sessionId": entry.get("sessionId"),
        "path": str(session_store),
        "sessionFile": entry.get("sessionFile"),
    }


def restart_openclaw_gateway() -> dict[str, Any]:
    target = f"gui/{os.getuid()}/{OPENCLAW_GATEWAY_LABEL}"
    proc = subprocess.run(
        ["launchctl", "kickstart", "-k", target],
        check=False,
        capture_output=True,
        text=True,
        timeout=30,
    )
    return {
        "ok": proc.returncode == 0,
        "target": target,
        "exitCode": int(proc.returncode),
        "stdout": (proc.stdout or "").strip()[:4000],
        "stderr": (proc.stderr or "").strip()[:4000],
    }


def emit_success(stdout: str, json_requested: bool) -> None:
    if not stdout:
        return
    if json_requested:
        print(stdout)
        return
    try:
        data = json.loads(stdout)
    except Exception:
        print(stdout)
        return
    if isinstance(data, dict) and data.get("ok"):
        print(f"✅ 已同步 Codex -> OpenClaw: {data.get('name')} ({data.get('email') or 'unknown'})")
        return
    print(stdout)


def emit_failure(stderr: str, stdout: str, json_requested: bool) -> None:
    text = stderr or stdout or "sync failed"
    if json_requested:
        if stdout:
            print(stdout)
        else:
            print(json.dumps({"ok": False, "error": text}, ensure_ascii=False, indent=2))
        return
    print(text, file=sys.stderr)


def main() -> int:
    args, forward_args = parse_args()
    json_requested = "--json" in forward_args
    watch_mode = bool(args.watch_mode)
    previous_status = load_previous_status()

    inventory_sha, inventory_mtime = compute_inventory_signature()
    inventory_sig = f"{inventory_mtime}:{inventory_sha}" if inventory_sha and inventory_mtime is not None else ""
    previous_inventory_sig = current_cockpit_processed()
    cockpit_summary = None
    if inventory_sig and (not watch_mode or inventory_sig != previous_inventory_sig):
        cockpit_summary = reconcile_cockpit_inventory()
        mark_cockpit_processed(inventory_sha, inventory_mtime)

    if not CODEX_AUTH_FILE.exists():
        payload = write_status(
            result="codex-auth-missing",
            message=f"Codex auth file not found: {CODEX_AUTH_FILE}",
            codex_current={"path": str(CODEX_AUTH_FILE)},
            watch_mode=watch_mode,
            signature_sha=None,
            signature_mtime=None,
            cockpit_summary=cockpit_summary,
        )
        if json_requested:
            print(json.dumps(payload, ensure_ascii=False, indent=2))
        return 0 if watch_mode else 1

    signature_sha, signature_mtime = compute_signature(CODEX_AUTH_FILE)
    processed = current_processed()
    current_sig = f"{signature_mtime}:{signature_sha}"
    if watch_mode and processed == current_sig and inventory_sig == previous_inventory_sig:
        return 0

    codex_current = read_codex_identity(CODEX_AUTH_FILE)
    rc, stdout, stderr = run_import(forward_args)

    if rc == 0:
        data = json.loads(stdout) if stdout else {}
        cockpit_pointer = sync_cockpit_current_pointer(data.get("name"))
        codex_saved = persist_codex_saved_auth(str(data.get("name") or ""))
        disruptive_refresh = not same_synced_identity(previous_status, data.get("name"), data.get("accountId"))
        if disruptive_refresh:
            session_reset = clear_primary_session_pointer(PRIMARY_AGENT)
            gateway_restart = restart_openclaw_gateway()
            session_alias_restore = restore_primary_session_pointer(PRIMARY_AGENT)
        else:
            session_reset = {
                "ok": True,
                "removed": [],
                "path": str(session_store_path_for_agent(PRIMARY_AGENT)),
                "reason": "same-account-skip",
            }
            gateway_restart = {
                "ok": True,
                "target": f"gui/{os.getuid()}/{OPENCLAW_GATEWAY_LABEL}",
                "exitCode": 0,
                "stdout": "",
                "stderr": "",
                "reason": "same-account-skip",
            }
            session_alias_restore = restore_primary_session_pointer(PRIMARY_AGENT)
        synced_account = {
            "name": data.get("name"),
            "email": data.get("email"),
            "accountId": data.get("accountId"),
            "expires": data.get("expires"),
            "disruptiveRefresh": disruptive_refresh,
        }
        if cockpit_pointer:
            synced_account["cockpitPointer"] = cockpit_pointer
        if codex_saved:
            synced_account["codexSaved"] = codex_saved
        synced_account["sessionReset"] = session_reset
        synced_account["gatewayRestart"] = gateway_restart
        synced_account["sessionAliasRestore"] = session_alias_restore
        payload = write_status(
            result="synced",
            message=f"Synced current Codex auth into OpenClaw as {data.get('name')}",
            codex_current=codex_current,
            watch_mode=watch_mode,
            signature_sha=signature_sha,
            signature_mtime=signature_mtime,
            cockpit_summary=cockpit_summary,
            synced_account=synced_account,
            last_success_at=now_iso(),
        )
        mark_processed(signature_sha, signature_mtime)
        emit_success(stdout, json_requested)
        return 0

    failure_text = stderr or stdout or "sync failed"
    unknown_account = "还没有对应的 OpenClaw 账号" in failure_text
    result = "unknown-account" if unknown_account else "sync-error"
    payload = write_status(
        result=result,
        message=failure_text,
        codex_current=codex_current,
        watch_mode=watch_mode,
        signature_sha=signature_sha,
        signature_mtime=signature_mtime,
        cockpit_summary=cockpit_summary,
    )
    if unknown_account or not watch_mode:
        if watch_mode and unknown_account:
            mark_processed(signature_sha, signature_mtime)
        emit_failure(stderr, stdout, json_requested)
        return 0 if watch_mode and unknown_account else 1

    emit_failure(stderr, stdout, json_requested)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
