# yitu-openai-account-manager

Public-safe release candidate for the `yitu-openai-account-manager` OpenClaw skill.

## What it does

- Manage OpenClaw `openai-codex` account snapshots
- Sync current Codex CLI auth into OpenClaw
- Optionally follow Cockpit account switches
- Prefer proactive rotation from real quota probe data
- Install local launchd helpers from config instead of shipping machine-bound plist files

## Repo layout

- `yitu-openai-account-manager/` — publishable skill folder

## Local setup

1. Copy `yitu-openai-account-manager/config/local.example.json` to `yitu-openai-account-manager/config/local.json`
2. Adjust workspace / agent / Cockpit paths if needed
3. Install runtime helpers:

```bash
python3 yitu-openai-account-manager/scripts/install_runtime.py --reload
```

## Package as a skill

If OpenClaw's skill-creator is installed:

```bash
python3 /opt/homebrew/lib/node_modules/openclaw/skills/skill-creator/scripts/package_skill.py \
  yitu-openai-account-manager \
  ./dist
```

## Notes

This release intentionally excludes machine-bound plist files and private migration assumptions from the original local setup.
