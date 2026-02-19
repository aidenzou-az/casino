#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

PID="logs/v24_hypervisor.pid"
if [[ ! -f "$PID" ]]; then
  echo "v24 hypervisor pid not found"
  exit 0
fi

pid="$(cat "$PID" 2>/dev/null || true)"
if [[ -z "$pid" ]]; then
  rm -f "$PID"
  echo "empty pid file removed"
  exit 0
fi

if kill -0 "$pid" 2>/dev/null; then
  kill "$pid" || true
  sleep 1
  if kill -0 "$pid" 2>/dev/null; then
    kill -9 "$pid" || true
  fi
  echo "stopped v24 hypervisor pid=$pid"
else
  echo "v24 hypervisor not running"
fi

rm -f "$PID"

