#!/bin/zsh
set -euo pipefail

OPENCLAW_BIN="${OPENCLAW_BIN:-/opt/homebrew/bin/openclaw}"
PATH_VALUE="${PATH_VALUE:-/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin}"

/bin/launchctl setenv OPENCLAW_CLI_PATH "$OPENCLAW_BIN"
/bin/launchctl setenv PATH "$PATH_VALUE"

echo "OPENCLAW_CLI_PATH=$OPENCLAW_BIN"
echo "PATH=$PATH_VALUE"
