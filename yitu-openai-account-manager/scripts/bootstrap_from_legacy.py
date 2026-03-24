#!/usr/bin/env python3
from __future__ import annotations

import argparse
import base64
import json
import os
import time
from pathlib import Path
from typing import Any

OPENCLAW_HOME = Path.home() / '.openclaw'
STATE_DIR = OPENCLAW_HOME / 'openai-codex-accounts'
PROFILES_DIR = STATE_DIR / 'profiles'
META_FILE = STATE_DIR / 'accounts.json'
LEGACY_VAULT = OPENCLAW_HOME / 'agents' / 'main' / 'agent' / 'auth-profiles.codex-failover.json'
CANONICAL_PROFILE = 'openai-codex:default'


def decode_jwt_payload(token: str | None) -> dict[str, Any]:
    if not token or token.count('.') != 2:
        return {}
    try:
        payload = token.split('.')[1] + '=' * (-len(token.split('.')[1]) % 4)
        return json.loads(base64.urlsafe_b64decode(payload.encode()).decode())
    except Exception:
        return {}


def identity_from_profile(profile: dict[str, Any]) -> dict[str, Any]:
    payload = decode_jwt_payload(profile.get('access'))
    openai_profile = payload.get('https://api.openai.com/profile', {}) if isinstance(payload, dict) else {}
    auth = payload.get('https://api.openai.com/auth', {}) if isinstance(payload, dict) else {}
    return {
        'email': openai_profile.get('email'),
        'accountId': profile.get('accountId') or auth.get('chatgpt_account_id'),
        'userId': auth.get('user_id'),
        'planType': auth.get('chatgpt_plan_type'),
        'expires': profile.get('expires'),
    }


def ensure_dirs() -> None:
    PROFILES_DIR.mkdir(parents=True, exist_ok=True)
    if not META_FILE.exists():
        META_FILE.write_text(json.dumps({'accounts': {}, 'active': None}, ensure_ascii=False, indent=2), 'utf-8')
        os.chmod(META_FILE, 0o600)
    try:
        os.chmod(PROFILES_DIR, 0o700)
    except Exception:
        pass


def load_json(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {}
    return json.loads(path.read_text('utf-8'))


def save_json(path: Path, data: dict[str, Any], mode: int | None = None) -> None:
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), 'utf-8')
    if mode is not None:
        try:
            os.chmod(path, mode)
        except Exception:
            pass


def choose_name(profile_id: str, email: str | None, current_name: str, seen_emails: dict[str, str]) -> str | None:
    suffix = profile_id.split(':', 1)[1] if ':' in profile_id else profile_id
    if suffix == current_name:
        return current_name
    existing = seen_emails.get(email or '') if email else None
    if existing:
        return None
    return suffix or current_name


def main() -> None:
    parser = argparse.ArgumentParser(description='Bootstrap yitu account manager state from a legacy OpenClaw vault')
    parser.add_argument('--current-name', required=True, help='Name to assign to the currently active account')
    parser.add_argument('--skip-default', action='store_true', help='Skip legacy openai-codex:default when duplicate handling is not needed')
    args = parser.parse_args()

    ensure_dirs()
    meta = load_json(META_FILE) or {'accounts': {}, 'active': None}
    meta.setdefault('accounts', {})

    vault = load_json(LEGACY_VAULT)
    profiles = vault.get('profiles', {}) if isinstance(vault, dict) else {}
    if not isinstance(profiles, dict) or not profiles:
        raise SystemExit(f'No legacy profiles found in {LEGACY_VAULT}')

    seen_emails: dict[str, str] = {}
    imported = []
    active_name = args.current_name

    for profile_id, profile in profiles.items():
        if not isinstance(profile, dict):
            continue
        suffix = profile_id.split(':', 1)[1] if ':' in profile_id else profile_id
        if suffix == 'default' and args.skip_default:
            continue

        ident = identity_from_profile(profile)
        email = ident.get('email')
        target_name = choose_name(profile_id, email, active_name, seen_emails)
        if not target_name:
            continue
        if email:
            seen_emails[email] = target_name

        snap = PROFILES_DIR / f'{target_name}.json'
        save_json(snap, profile, mode=0o600)
        meta['accounts'][target_name] = {
            **ident,
            'savedAt': int(meta.get('accounts', {}).get(target_name, {}).get('savedAt') or time.time()),
            'snapshot': str(snap),
            'profileId': f"openai-codex:{email}" if email else CANONICAL_PROFILE,
            'autoDiscovered': False,
        }
        imported.append({'name': target_name, 'email': email, 'accountId': ident.get('accountId')})

    meta['active'] = active_name
    save_json(META_FILE, meta, mode=0o600)
    print(json.dumps({'ok': True, 'active': active_name, 'imported': imported, 'meta': str(META_FILE)}, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
