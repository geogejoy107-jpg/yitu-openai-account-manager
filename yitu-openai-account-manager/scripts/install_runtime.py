#!/usr/bin/env python3
from __future__ import annotations

import argparse
import os
import plistlib
import stat
import subprocess
from pathlib import Path

from yitu_skill_config import build_settings


def write_text(path: Path, content: str, mode: int | None = None) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    if mode is not None:
        path.chmod(mode)


def render_wrapper(workspace_script: str) -> str:
    return f"""#!/bin/zsh
set -euo pipefail

HOME_DIR="${{HOME:-$(python3 -c 'from pathlib import Path; print(Path.home())')}}"
exec "$HOME_DIR/.openclaw/workspace/skills/yitu-openai-account-manager/scripts/{Path(workspace_script).name}" "$@"
"""


def plist_dict(
    label: str,
    program_arguments: list[str],
    working_directory: str,
    stdout_path: str,
    stderr_path: str,
    env: dict[str, str] | None = None,
    start_interval: int | None = None,
) -> dict:
    data: dict = {
        "Label": label,
        "ProgramArguments": program_arguments,
        "RunAtLoad": True,
        "WorkingDirectory": working_directory,
        "StandardOutPath": stdout_path,
        "StandardErrorPath": stderr_path,
    }
    if env:
        data["EnvironmentVariables"] = env
    if start_interval is not None:
        data["StartInterval"] = start_interval
    return data


def write_plist(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("wb") as fh:
        plistlib.dump(data, fh, sort_keys=False)


def maybe_run(cmd: list[str]) -> None:
    try:
        subprocess.run(
            cmd,
            check=False,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=10,
        )
    except subprocess.TimeoutExpired:
        return


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--reload", action="store_true")
    args = parser.parse_args()

    settings = build_settings(__file__)
    home = Path.home()
    openclaw_home = Path(settings["paths"]["openclaw_home"])
    workspace_dir = Path(settings["workspace_dir"])
    logs_dir = Path(settings["paths"]["logs_dir"])
    skill_install_dir = openclaw_home / "skills" / "yitu-openai-account-manager" / "scripts"
    launchagents_dir = home / "Library" / "LaunchAgents"
    labels = settings["launchagents"]
    env_path = settings["env"].get("path", os.environ.get("PATH", ""))
    openclaw_bin = next(
        (p for p in settings["openclaw"].get("bin_candidates", []) if Path(p).exists()),
        settings["openclaw"].get("bin_candidates", ["/opt/homebrew/bin/openclaw"])[0],
    )

    wrapper_targets = [
        settings["scripts"]["account_manager"],
        settings["scripts"]["sync"].replace(".py", ".sh"),
        settings["scripts"]["auto_switch"],
    ]
    for target in wrapper_targets:
        target_name = Path(target).name
        if target_name.endswith(".py"):
            continue
        write_text(
            skill_install_dir / target_name,
            render_wrapper(target),
            stat.S_IRWXU | stat.S_IRGRP | stat.S_IROTH,
        )

    common_env = {
        "OPENCLAW_PRIMARY_AGENT": settings["openclaw"]["primary_agent"],
        "OPENCLAW_BIN": openclaw_bin,
        "PATH": env_path,
    }

    sync_label = labels["codex_openclaw_sync"]["label"]
    write_plist(
        launchagents_dir / f"{sync_label}.plist",
        plist_dict(
            sync_label,
            [settings["scripts"]["sync"].replace(".py", ".sh")],
            str(workspace_dir),
            str(logs_dir / "yitu-codex-openclaw-sync.log"),
            str(logs_dir / "yitu-codex-openclaw-sync.log"),
            env=common_env,
            start_interval=int(labels["codex_openclaw_sync"]["start_interval_seconds"]),
        ),
    )

    auto_label = labels["openai_auto_switch"]["label"]
    write_plist(
        launchagents_dir / f"{auto_label}.plist",
        plist_dict(
            auto_label,
            ["/bin/zsh", settings["scripts"]["auto_switch"]],
            str(workspace_dir),
            str(logs_dir / "yitu-openai-auto-switch.out.log"),
            str(logs_dir / "yitu-openai-auto-switch.err.log"),
            env=common_env,
            start_interval=int(labels["openai_auto_switch"]["start_interval_seconds"]),
        ),
    )

    error_env = {
        **common_env,
        "YITU_OPENAI_AUTO_SWITCH_INACTIVE_MINUTES": "0",
        "YITU_OPENAI_ERROR_WATCH_DEBOUNCE_SECONDS": "120",
        "YITU_OPENAI_ERROR_WATCH_ENSURE_LIVE_TIMEOUT_SECONDS": "75",
    }
    error_label = labels["openai_error_watch"]["label"]
    write_plist(
        launchagents_dir / f"{error_label}.plist",
        plist_dict(
            error_label,
            ["/bin/zsh", settings["scripts"]["account_manager"], "error-watch"],
            str(workspace_dir),
            str(logs_dir / "yitu-openai-error-watch.out.log"),
            str(logs_dir / "yitu-openai-error-watch.err.log"),
            env=error_env,
            start_interval=int(labels["openai_error_watch"]["start_interval_seconds"]),
        ),
    )

    env_label = labels["cockpit_openclaw_env"]["label"]
    write_plist(
        launchagents_dir / f"{env_label}.plist",
        plist_dict(
            env_label,
            [settings["scripts"]["cockpit_env"]],
            str(workspace_dir),
            str(logs_dir / "yitu-cockpit-openclaw-env.log"),
            str(logs_dir / "yitu-cockpit-openclaw-env.log"),
        ),
    )

    if args.reload:
        for label in [sync_label, auto_label, error_label, env_label]:
            plist = launchagents_dir / f"{label}.plist"
            maybe_run(["launchctl", "bootout", f"gui/{os.getuid()}/{label}"])
            maybe_run(["launchctl", "bootstrap", f"gui/{os.getuid()}", str(plist)])

    print("installed wrappers and launchagents")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
