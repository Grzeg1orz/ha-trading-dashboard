#!/usr/bin/env bash
# Local dev run (no Home Assistant): mock exchanges on :9101, add-on UI on http://127.0.0.1:8099
# Usage: dev/run_dev.sh [python]   (python needs aiohttp + cryptography)
set -euo pipefail
cd "$(dirname "$0")/.."
PY="${1:-python3}"
mkdir -p dev/data dev/config
"$PY" dev/mock_exchanges.py &
MOCK=$!
trap 'kill $MOCK 2>/dev/null || true' EXIT
sleep 2
cd trading_dashboard
DEV_ALLOW_HTTP=1 OPTIONS_PATH=../dev/options.demo.json DATA_DIR=../dev/data CONFIG_DIR=../dev/config \
  HOST=127.0.0.1 PORT=8099 "$PY" -m app.main
