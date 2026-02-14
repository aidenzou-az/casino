#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT_DIR"

PID_FILE="logs/paper_checkpoint_monitor.pid"
if [[ ! -f "$PID_FILE" ]]; then
  echo "checkpoint monitor pid file not found"
  exit 0
fi

pid="$(cat "$PID_FILE" || true)"
if [[ -z "$pid" ]]; then
  echo "checkpoint monitor pid file empty"
  exit 0
fi

if ps -p "$pid" >/dev/null 2>&1; then
  echo "stopping checkpoint monitor pid=$pid"
  kill -TERM "$pid" || true
else
  echo "checkpoint monitor already stopped: pid=$pid"
fi
