#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

PID="logs/v24_hypervisor.pid"
LOG="logs/v24_hypervisor.jsonl"

if [[ ! -f "$PID" ]]; then
  echo "v24_hypervisor: down (pid file missing)"
  exit 0
fi

pid="$(cat "$PID" 2>/dev/null || true)"
if [[ -z "$pid" ]] || ! kill -0 "$pid" 2>/dev/null; then
  echo "v24_hypervisor: down (stale pid)"
  exit 0
fi

echo "v24_hypervisor: up pid=$pid"
if [[ -f "$LOG" ]]; then
  tail -n 5 "$LOG"
else
  echo "no health log yet: $LOG"
fi

