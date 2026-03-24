#!/bin/zsh
set -euo pipefail

SCRIPT_DIR="$(cd -- "$(dirname -- "$0")" && pwd)"
PY_CONFIG="${YITU_OPENAI_ACCOUNT_MANAGER_PYTHON:-python3}"
CONFIG_SCRIPT="$SCRIPT_DIR/yitu_skill_config.py"
eval "$("$PY_CONFIG" "$CONFIG_SCRIPT" env)"

WORKSPACE="${OPENCLAW_WORKSPACE_DIR}"
LOGDIR="$WORKSPACE/logs"
LOGFILE="$LOGDIR/yitu-openai-auto-switch.log"
STATEDIR="${YITU_CODEX_OPENCLAW_SYNC_STATE_DIR}"
STATEFILE="$STATEDIR/yitu-openai-auto-switch-status.json"
MANUAL_HOLD_FILE="$STATEDIR/yitu-openai-manual-hold.json"
WRAPPER="$SCRIPT_DIR/yitu-openai-account-manager.sh"
FIVE_HOUR_SWITCH_AT="${YITU_OPENAI_AUTO_SWITCH_FIVE_HOUR_SWITCH_AT:-80}"
FIVE_HOUR_HARD_SWITCH_AT="${YITU_OPENAI_AUTO_SWITCH_FIVE_HOUR_HARD_SWITCH_AT:-90}"
WEEKLY_SWITCH_AT="${YITU_OPENAI_AUTO_SWITCH_WEEKLY_SWITCH_AT:-90}"
WEEKLY_HARD_SWITCH_AT="${YITU_OPENAI_AUTO_SWITCH_WEEKLY_HARD_SWITCH_AT:-95}"
# The previous default of 3 minutes blocked soft pre-rotation almost constantly
# for active chat lanes. Default to immediate proactive switching instead.
INACTIVE_MINUTES="${YITU_OPENAI_AUTO_SWITCH_INACTIVE_MINUTES:-0}"
mkdir -p "$LOGDIR" "$STATEDIR"

cd "$WORKSPACE"

hold_raw=$(python3 - "$MANUAL_HOLD_FILE" <<'PY'
import json, pathlib, sys, time
path = pathlib.Path(sys.argv[1])
if not path.exists():
    raise SystemExit(0)
try:
    data = json.loads(path.read_text())
except Exception:
    raise SystemExit(0)
hold_until = int(data.get("holdUntil") or 0)
now = int(time.time())
if hold_until > now:
    print(json.dumps({
        "active": True,
        "remainingSeconds": hold_until - now,
        **data,
    }, ensure_ascii=False))
PY
)

if [[ -n "$hold_raw" ]]; then
  python3 - "$hold_raw" "$STATEFILE" <<'PY'
import datetime, json, pathlib, sys
hold = json.loads(sys.argv[1])
statefile = pathlib.Path(sys.argv[2])
ts = datetime.datetime.now().isoformat()
payload = {
    "service": "com.yitu.openai-auto-switch",
    "lastAttemptAt": ts,
    "lastResult": "manual-hold",
    "mode": "manual-hold",
    "message": f"Skipping auto-switch during manual hold for {hold.get('openclawName') or hold.get('email') or 'unknown'} ({hold.get('remainingSeconds')}s left)",
    "manualHold": hold,
}
statefile.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding='utf-8')
PY
  exit 0
fi

tmp_out=$(mktemp)
out=""
rc=0
cmd=(
  "$WRAPPER"
  ensure-live
  --json
  --five-hour-switch-at "$FIVE_HOUR_SWITCH_AT"
  --five-hour-hard-switch-at "$FIVE_HOUR_HARD_SWITCH_AT"
  --weekly-switch-at "$WEEKLY_SWITCH_AT"
  --weekly-hard-switch-at "$WEEKLY_HARD_SWITCH_AT"
  --no-fallback-model-switch
  --inactive-minutes "$INACTIVE_MINUTES"
)
set +e
"${cmd[@]}" >"$tmp_out" 2>&1
rc=$?
set -e
out="$(cat "$tmp_out")"
rm -f "$tmp_out"

python3 - "$out" "$LOGFILE" "$STATEFILE" "$rc" <<'PY'
import datetime, json, pathlib, sys
raw = sys.argv[1]
logfile = pathlib.Path(sys.argv[2])
statefile = pathlib.Path(sys.argv[3])
rc = int(sys.argv[4])
ts = datetime.datetime.now().isoformat()
try:
    data = json.loads(raw)
except Exception:
    with logfile.open('a', encoding='utf-8') as f:
        f.write(f"{ts} ERROR rc={rc} {raw}\n")
    statefile.write_text(json.dumps({
        "service": "com.yitu.openai-auto-switch",
        "lastAttemptAt": ts,
        "lastResult": "error",
        "exitCode": rc,
        "raw": raw,
    }, ensure_ascii=False, indent=2), encoding='utf-8')
    raise SystemExit(1 if rc else 0)

mode = data.get('mode') or ('error' if rc else 'unknown')
payload = {
    "service": "com.yitu.openai-auto-switch",
    "lastAttemptAt": ts,
    "exitCode": rc,
    **data,
}
statefile.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding='utf-8')
interesting = mode in {'account', 'fallback-model', 'blocked-active-sessions', 'no-eligible-account'}
if interesting or rc:
    with logfile.open('a', encoding='utf-8') as f:
        f.write(json.dumps({'ts': ts, 'exitCode': rc, **data}, ensure_ascii=False) + '\n')
raise SystemExit(0 if mode in {'account', 'keep-current', 'blocked-active-sessions', 'no-eligible-account'} else (1 if rc else 0))
PY
