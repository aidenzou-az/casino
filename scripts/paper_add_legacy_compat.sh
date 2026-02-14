#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT_DIR"

if [[ -f logs/paper_safe_d_legacycompat.pid ]]; then
  pid="$(cat logs/paper_safe_d_legacycompat.pid || true)"
  if [[ -n "$pid" ]] && ps -p "$pid" >/dev/null 2>&1; then
    echo "V-D legacy_compat already running pid=$pid"
    exit 0
  fi
fi

echo "Starting V-D legacy_compat (old safe env shape) ..."

env \
  BOT_MODE=phase2 \
  BOT_LOG_PATH=logs/bot_safe_d_legacycompat.jsonl \
  BOT_REPORT_LOG_PATH=logs/reports_safe_d_legacycompat.jsonl \
  BOT_SLACK_ENABLED=false \
  BOT_EST_TAKER_FEE=0.0 \
  BOT_DRIFT_SUPPRESS_FACTOR=0.3 \
  BOT_TOXIC_FLOOR=20 \
  BOT_TOXIC_CAP=120 \
  BOT_BB_TH=50 \
  BOT_DD_TH=50 \
  BOT_K=0.27951736 \
  BOT_TRADE_SIZE=6 \
  BOT_C_FLOOR=0.02 \
  BOT_EST_MAKER_FRICTION=0.003 \
  BOT_SIGMA_FLOOR=0.00050002 \
  BOT_M0=0.02 \
  BOT_DELTA_ORACLE=50.66506868 \
  python -m src.main --mode phase2
