#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

mkdir -p logs
OUT="logs/v24_hypervisor.out"
PID="logs/v24_hypervisor.pid"

if [[ -f "$PID" ]]; then
  old="$(cat "$PID" 2>/dev/null || true)"
  if [[ -n "${old}" ]] && kill -0 "$old" 2>/dev/null; then
    echo "v24 hypervisor already running: pid=$old"
    exit 0
  fi
fi

BOT_V24_ENABLED=true \
python -m src.v24.hypervisor --mode observe --runtime-config configs/v24_runtime.json >"$OUT" 2>&1 &
echo $! >"$PID"
echo "started v24 hypervisor pid=$(cat "$PID") out=$OUT"

