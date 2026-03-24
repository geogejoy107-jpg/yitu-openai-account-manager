#!/bin/zsh
set -euo pipefail

SCRIPT_DIR="$(cd -- "$(dirname -- "$0")" && pwd)"
SKILL_ROOT="$(cd -- "$SCRIPT_DIR/.." && pwd)"
PY_OPENCLAW="${YITU_OPENAI_ACCOUNT_MANAGER_PYTHON:-python3}"
CONFIG_SCRIPT="$SCRIPT_DIR/yitu_skill_config.py"
eval "$("$PY_OPENCLAW" "$CONFIG_SCRIPT" env)"

WORKSPACE="${OPENCLAW_WORKSPACE_DIR}"
OPENCLAW_SCRIPT="${YITU_OPENCLAW_MULTI_ACCOUNT_SCRIPT}"
CODEX_SCRIPT="${YITU_CODEX_SWITCHER_SCRIPT}"
STATUS_SCRIPT="$SCRIPT_DIR/yitu-openai-account-status.py"
SYNC_SCRIPT="$SCRIPT_DIR/yitu-codex-openclaw-sync.py"
ENSURE_LIVE_SCRIPT="$SCRIPT_DIR/yitu-openai-ensure-live.py"
ERROR_WATCH_SCRIPT="$SCRIPT_DIR/yitu-openai-error-watch.py"
COCKPIT_CLI_SCRIPT="${YITU_COCKPIT_CLI_SCRIPT}"
INSTALL_RUNTIME_SCRIPT="${YITU_INSTALL_RUNTIME_SCRIPT}"
PRIMARY_AGENT="${OPENCLAW_PRIMARY_AGENT}"
RUNTIME_PROBE_AGENT="${OPENCLAW_RUNTIME_PROBE_AGENT}"
PY_CODEX="${YITU_CODEX_SWITCHER_PYTHON:-python3.11}"
OPENCLAW_BIN_DEFAULT="/opt/homebrew/bin/openclaw"
export PATH

if [[ -z "${OPENCLAW_BIN:-}" && -x "$OPENCLAW_BIN_DEFAULT" ]]; then
  export OPENCLAW_BIN="$OPENCLAW_BIN_DEFAULT"
fi
export OPENCLAW_RUNTIME_PROBE_AGENT="$RUNTIME_PROBE_AGENT"

if [[ $# -lt 1 ]]; then
  cat <<'EOF'
Usage:
  yitu-openai-account-manager.sh status
  yitu-openai-account-manager.sh list [--probe]
  yitu-openai-account-manager.sh add --name <name>
  yitu-openai-account-manager.sh use <name> [--force-cockpit-source]
  yitu-openai-account-manager.sh ensure-live [extra args]
  yitu-openai-account-manager.sh cockpit-scan-switch [extra args]
  yitu-openai-account-manager.sh error-watch
  yitu-openai-account-manager.sh auto [extra args]
  yitu-openai-account-manager.sh cockpit-list [--json]
  yitu-openai-account-manager.sh cockpit-use <selector> [--json]
  yitu-openai-account-manager.sh cockpit-scan-switch [--json]
  yitu-openai-account-manager.sh codex-list
  yitu-openai-account-manager.sh codex-use <name>
  yitu-openai-account-manager.sh codex-sync-current [--name <name>] [--no-create] [--json]
  yitu-openai-account-manager.sh codex-import <codex-name> [--name <openclaw-name>] [--json]
  yitu-openai-account-manager.sh codex-use-openclaw <name>
  yitu-openai-account-manager.sh codex-auto-openclaw [--json]
  yitu-openai-account-manager.sh install-runtime [--reload]
EOF
  exit 1
fi

cmd="$1"
shift || true

case "$cmd" in
  status)
    OPENCLAW_PRIMARY_AGENT="$PRIMARY_AGENT" "$PY_OPENCLAW" "$STATUS_SCRIPT" "$@"
    ;;
  list)
    OPENCLAW_PRIMARY_AGENT="$PRIMARY_AGENT" "$PY_OPENCLAW" "$OPENCLAW_SCRIPT" list "$@"
    ;;
  add)
    OPENCLAW_PRIMARY_AGENT="$PRIMARY_AGENT" "$PY_OPENCLAW" "$OPENCLAW_SCRIPT" add "$@"
    ;;
  use)
    OPENCLAW_PRIMARY_AGENT="$PRIMARY_AGENT" "$PY_OPENCLAW" "$OPENCLAW_SCRIPT" use "$@"
    ;;
  ensure-live)
    OPENCLAW_PRIMARY_AGENT="$PRIMARY_AGENT" "$PY_OPENCLAW" "$ENSURE_LIVE_SCRIPT" "$@"
    ;;
  cockpit-scan-switch)
    OPENCLAW_PRIMARY_AGENT="$PRIMARY_AGENT" "$PY_OPENCLAW" "$COCKPIT_CLI_SCRIPT" scan-switch "$@"
    ;;
  error-watch)
    OPENCLAW_PRIMARY_AGENT="$PRIMARY_AGENT" "$PY_OPENCLAW" "$ERROR_WATCH_SCRIPT" "$@"
    ;;
  auto)
    OPENCLAW_PRIMARY_AGENT="$PRIMARY_AGENT" "$PY_OPENCLAW" "$OPENCLAW_SCRIPT" auto "$@"
    ;;
  cockpit-list)
    OPENCLAW_PRIMARY_AGENT="$PRIMARY_AGENT" "$PY_OPENCLAW" "$COCKPIT_CLI_SCRIPT" list "$@"
    ;;
  cockpit-use)
    OPENCLAW_PRIMARY_AGENT="$PRIMARY_AGENT" "$PY_OPENCLAW" "$COCKPIT_CLI_SCRIPT" use "$@"
    ;;
  cron-check)
    OPENCLAW_PRIMARY_AGENT="$PRIMARY_AGENT" "$PY_OPENCLAW" "$OPENCLAW_SCRIPT" cron-check "$@"
    ;;
  codex-list)
    "$PY_CODEX" "$CODEX_SCRIPT" list "$@"
    ;;
  codex-use)
    "$PY_CODEX" "$CODEX_SCRIPT" use "$@"
    ;;
  codex-auto)
    "$PY_CODEX" "$CODEX_SCRIPT" auto "$@"
    ;;
  codex-sync-current)
    OPENCLAW_PRIMARY_AGENT="$PRIMARY_AGENT" "$PY_OPENCLAW" "$SYNC_SCRIPT" "$@"
    ;;
  codex-import)
    OPENCLAW_PRIMARY_AGENT="$PRIMARY_AGENT" "$PY_OPENCLAW" "$OPENCLAW_SCRIPT" import-codex "$@"
    ;;
  codex-use-openclaw)
    if [[ $# -lt 1 ]]; then
      echo "Usage: yitu-openai-account-manager.sh codex-use-openclaw <name>" >&2
      exit 1
    fi
    name="$1"
    shift || true
    "$PY_CODEX" "$CODEX_SCRIPT" use "$name"
    OPENCLAW_PRIMARY_AGENT="$PRIMARY_AGENT" "$PY_OPENCLAW" "$SYNC_SCRIPT" --name "$name" "$@"
    ;;
  codex-auto-openclaw)
    "$PY_CODEX" "$CODEX_SCRIPT" auto "$@"
    OPENCLAW_PRIMARY_AGENT="$PRIMARY_AGENT" "$PY_OPENCLAW" "$SYNC_SCRIPT" --no-create
    ;;
  install-runtime)
    "$PY_OPENCLAW" "$INSTALL_RUNTIME_SCRIPT" "$@"
    ;;
  *)
    echo "Unknown command: $cmd" >&2
    exit 1
    ;;
esac
