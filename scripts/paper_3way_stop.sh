#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT_DIR"

PID_FILES=(
  "logs/paper_safe_a.pid"
  "logs/paper_safe_b_v22.pid"
  "logs/paper_safe_c_v23shadow.pid"
  "logs/paper_safe_d_legacycompat.pid"
)

stop_one() {
  local pid_file="$1"
  if [[ ! -f "$pid_file" ]]; then
    return
  fi
  local pid
  pid="$(cat "$pid_file" || true)"
  if [[ -z "$pid" ]]; then
    return
  fi
  if ! ps -p "$pid" >/dev/null 2>&1; then
    echo "already stopped: pid=$pid ($pid_file)"
    return
  fi

  echo "stopping pid=$pid ($pid_file)"
  kill -TERM "$pid" || true

  local i
  for i in $(seq 1 20); do
    if ! ps -p "$pid" >/dev/null 2>&1; then
      echo "stopped pid=$pid"
      return
    fi
    sleep 0.5
  done

  echo "pid still alive after graceful wait: $pid"
}

for f in "${PID_FILES[@]}"; do
  stop_one "$f"
done

echo "remaining phase2 processes:"
ps -ax -o pid,command | rg "python -m src.main --mode phase2" || true
