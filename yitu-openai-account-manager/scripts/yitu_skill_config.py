#!/usr/bin/env python3
from __future__ import annotations

import json
import os
import shlex
import sys
from pathlib import Path
from typing import Any


def deep_merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    merged = dict(base)
    for key, value in override.items():
        if isinstance(value, dict) and isinstance(merged.get(key), dict):
            merged[key] = deep_merge(merged[key], value)
        else:
            merged[key] = value
    return merged


def load_json(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def skill_root_from_file(path: Path) -> Path:
    return path.resolve().parent.parent


def workspace_dir_from_skill_root(skill_root: Path) -> Path:
    env = os.environ.get("OPENCLAW_WORKSPACE_DIR")
    if env:
        return Path(env).expanduser().resolve()
    candidate = skill_root.parent.parent
    if candidate.name == "workspace":
        return candidate.resolve()
    return (Path.home() / ".openclaw" / "workspace").resolve()


def expand_template(value: Any, mapping: dict[str, str]) -> Any:
    if isinstance(value, str):
        result = value
        for key, replacement in mapping.items():
            result = result.replace("${" + key + "}", replacement)
        return os.path.expandvars(os.path.expanduser(result))
    if isinstance(value, list):
        return [expand_template(item, mapping) for item in value]
    if isinstance(value, dict):
        return {k: expand_template(v, mapping) for k, v in value.items()}
    return value


def build_settings(current_file: str | None = None) -> dict[str, Any]:
    current_path = Path(current_file or __file__).resolve()
    skill_root = skill_root_from_file(current_path)
    workspace_dir = workspace_dir_from_skill_root(skill_root)
    default_config = load_json(skill_root / "config" / "default.json")
    override_path = Path(
        os.environ.get(
            "YITU_OPENAI_ACCOUNT_MANAGER_CONFIG",
            str(skill_root / "config" / "local.json"),
        )
    ).expanduser()
    local_config = load_json(override_path)

    merged = deep_merge(default_config, local_config)
    mapping = {
        "HOME": str(Path.home()),
        "SKILL_ROOT": str(skill_root),
        "WORKSPACE_DIR": str(workspace_dir),
        "OPENCLAW_HOME": str(Path(os.environ.get("OPENCLAW_HOME", str(Path.home() / ".openclaw"))).expanduser()),
        "CODEX_HOME": str(Path(os.environ.get("CODEX_HOME", str(Path.home() / ".codex"))).expanduser()),
    }
    expanded = expand_template(merged, mapping)
    paths = dict(expanded.get("paths") or {})
    openclaw = dict(expanded.get("openclaw") or {})
    cockpit = dict(expanded.get("cockpit") or {})
    policy = dict(expanded.get("policy") or {})
    env_cfg = dict(expanded.get("env") or {})
    launchagents = dict(expanded.get("launchagents") or {})

    openclaw_home = Path(paths.get("openclaw_home", mapping["OPENCLAW_HOME"])).expanduser().resolve()
    codex_home = Path(paths.get("codex_home", mapping["CODEX_HOME"])).expanduser().resolve()
    state_dir = Path(paths.get("state_dir", str(workspace_dir / "state"))).expanduser().resolve()
    logs_dir = Path(paths.get("logs_dir", str(workspace_dir / "logs"))).expanduser().resolve()
    cockpit_legacy_home = Path(paths.get("cockpit_legacy_home", str(Path.home() / "Library/Application Support/com.antigravity.cockpit-tools"))).expanduser().resolve()
    cockpit_runtime_home = Path(paths.get("cockpit_runtime_home", str(Path.home() / ".antigravity_cockpit"))).expanduser().resolve()

    primary_agent = str(os.environ.get("OPENCLAW_PRIMARY_AGENT", openclaw.get("primary_agent", "main")))
    runtime_probe_agent = str(
        os.environ.get(
            "OPENCLAW_RUNTIME_PROBE_AGENT",
            f"{primary_agent}{openclaw.get('runtime_probe_agent_suffix', '-probe')}",
        )
    )

    return {
        "skill_root": str(skill_root),
        "workspace_dir": str(workspace_dir),
        "paths": {
            "openclaw_home": str(openclaw_home),
            "codex_home": str(codex_home),
            "state_dir": str(state_dir),
            "logs_dir": str(logs_dir),
            "cockpit_legacy_home": str(cockpit_legacy_home),
            "cockpit_runtime_home": str(cockpit_runtime_home),
        },
        "openclaw": {
            **openclaw,
            "primary_agent": primary_agent,
            "runtime_probe_agent": runtime_probe_agent,
            "runtime_probe_workspace": str(
                Path(
                    os.environ.get(
                        "OPENCLAW_RUNTIME_PROBE_WORKSPACE",
                        openclaw.get("runtime_probe_workspace", str(openclaw_home / "workspace")),
                    )
                ).expanduser().resolve()
            ),
            "gateway_label": os.environ.get(
                "OPENCLAW_GATEWAY_LAUNCHD_LABEL",
                openclaw.get("gateway_label", "ai.openclaw.gateway"),
            ),
            "bin_candidates": list(openclaw.get("bin_candidates") or []),
        },
        "cockpit": cockpit,
        "policy": policy,
        "env": env_cfg,
        "launchagents": launchagents,
        "scripts": {
            "account_manager": str(skill_root / "scripts" / "yitu-openai-account-manager.sh"),
            "cockpit_cli": str(skill_root / "scripts" / "yitu-cockpit-codex-cli.py"),
            "sync": str(skill_root / "scripts" / "yitu-codex-openclaw-sync.py"),
            "ensure_live": str(skill_root / "scripts" / "yitu-openai-ensure-live.py"),
            "status": str(skill_root / "scripts" / "yitu-openai-account-status.py"),
            "error_watch": str(skill_root / "scripts" / "yitu-openai-error-watch.py"),
            "auto_switch": str(skill_root / "scripts" / "yitu-openai-auto-switch.sh"),
            "cockpit_env": str(skill_root / "scripts" / "yitu-cockpit-openclaw-env.sh"),
            "install_runtime": str(skill_root / "scripts" / "install_runtime.py"),
            "multi_account": str(workspace_dir / "skills" / "openclaw-openai-multi-account" / "scripts" / "openclaw-openai-accounts.py"),
            "codex_switcher": str(workspace_dir / "skills" / "codex-account-switcher" / "codex-accounts.py"),
        },
        "config_files": {
            "default": str(skill_root / "config" / "default.json"),
            "local": str(override_path),
        },
    }


def print_env(settings: dict[str, Any]) -> None:
    exports = {
        "OPENCLAW_WORKSPACE_DIR": settings["workspace_dir"],
        "YITU_OPENAI_ACCOUNT_MANAGER_ROOT": settings["skill_root"],
        "YITU_CODEX_OPENCLAW_SYNC_STATE_DIR": settings["paths"]["state_dir"],
        "OPENCLAW_PRIMARY_AGENT": settings["openclaw"]["primary_agent"],
        "OPENCLAW_RUNTIME_PROBE_AGENT": settings["openclaw"]["runtime_probe_agent"],
        "OPENCLAW_RUNTIME_PROBE_WORKSPACE": settings["openclaw"]["runtime_probe_workspace"],
        "OPENCLAW_GATEWAY_LAUNCHD_LABEL": settings["openclaw"]["gateway_label"],
        "CODEX_HOME": settings["paths"]["codex_home"],
        "OPENCLAW_HOME": settings["paths"]["openclaw_home"],
        "YITU_COCKPIT_CLI_SCRIPT": settings["scripts"]["cockpit_cli"],
        "YITU_OPENCLAW_MULTI_ACCOUNT_SCRIPT": settings["scripts"]["multi_account"],
        "YITU_CODEX_SWITCHER_SCRIPT": settings["scripts"]["codex_switcher"],
        "YITU_INSTALL_RUNTIME_SCRIPT": settings["scripts"]["install_runtime"],
    }
    if settings["env"].get("path"):
        exports["PATH"] = settings["env"]["path"] + ":" + os.environ.get("PATH", "")
    lines = [f"export {key}={shlex.quote(str(value))}" for key, value in exports.items() if value]
    print("\n".join(lines))


def main(argv: list[str]) -> int:
    settings = build_settings()
    if len(argv) > 1 and argv[1] == "env":
        print_env(settings)
        return 0
    print(json.dumps(settings, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
