#!/bin/zsh
set -euo pipefail

SCRIPT_DIR="$(cd -- "$(dirname -- "$0")" && pwd)"
PY_SYNC="${YITU_CODEX_OPENCLAW_SYNC_PYTHON:-python3}"
CONFIG_SCRIPT="$SCRIPT_DIR/yitu_skill_config.py"
eval "$("$PY_SYNC" "$CONFIG_SCRIPT" env)"
SYNC_RUNNER="$SCRIPT_DIR/yitu-codex-openclaw-sync.py"

exec "$PY_SYNC" "$SYNC_RUNNER" --watch-mode --json --no-create
