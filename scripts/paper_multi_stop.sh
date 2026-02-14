#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT_DIR"

PID_FILE="logs/paper_multi.pid"

if [[ ! -f "$PID_FILE" ]]; then
  echo "no multi pid file"
  exit 0
fi

pid="$(cat "$PID_FILE" || true)"
if [[ -z "$pid" ]]; then
  echo "empty pid file"
  rm -f "$PID_FILE"
  exit 0
fi

if ! ps -p "$pid" >/dev/null 2>&1; then
  echo "process not alive pid=$pid"
  rm -f "$PID_FILE"
  exit 0
fi

echo "stopping pid=$pid"
kill -TERM "$pid"

for _ in {1..30}; do
  if ! ps -p "$pid" >/dev/null 2>&1; then
    rm -f "$PID_FILE"
    echo "stopped"
    exit 0
  fi
  sleep 1
done

echo "graceful stop timeout; force kill pid=$pid"
kill -KILL "$pid" || true
rm -f "$PID_FILE"
