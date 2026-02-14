#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT_DIR"

AB_DAY="${AB_DAY:-$(date -u +%F)}"
AB_DIR="$ROOT_DIR/logs/ab_${AB_DAY}"
mkdir -p "$AB_DIR"

if pgrep -f "python -m src.main --mode phase2" >/dev/null 2>&1; then
  echo "Found existing phase2 process. Stop them first before 3-way launch."
  exit 1
fi

COMMON_ENV=(
  "BOT_MODE=phase2"
  "BOT_EST_TAKER_FEE=0.0"
  "BOT_DRIFT_SUPPRESS_FACTOR=0.3"
  "BOT_TOXIC_FLOOR=20"
  "BOT_TOXIC_CAP=120"
  "BOT_BB_TH=50"
  "BOT_DD_TH=50"
  "BOT_K=0.27951736"
  "BOT_TRADE_SIZE=6"
  "BOT_C_FLOOR=0.02"
  "BOT_EST_MAKER_FRICTION=0.003"
  "BOT_SIGMA_FLOOR=0.00050002"
  "BOT_M0=0.02"
  "BOT_DELTA_ORACLE=50.66506868"
)

SIZER_ENV=(
  "BOT_POSITION_SIZER_ENABLED=true"
  "BOT_SIZING_MODE=hybrid"
  "BOT_SLIPPAGE_GATE_MODE=from_qexec"
  "BOT_NONCONVERGE_POLICY=epoch_safe_mode"
  "BOT_LAMBDA_KELLY=0.2"
  "BOT_CAPITAL_ALLOCATED_USDC=1000"
  "BOT_RISK_MIN_USDC=3"
  "BOT_RISK_MAX_USDC=8"
  "BOT_MAX_LOSS_PER_TRADE_USDC=6"
  "BOT_EDGE_MIN=0.01"
  "BOT_EDGE_MID=0.03"
  "BOT_EDGE_HIGH=0.05"
  "BOT_QEXEC_ITER_MAX=5"
  "BOT_QEXEC_ITER_TOL=0.01"
  "BOT_QEXEC_RETRY_SCALE=0.8"
  "BOT_QEXEC_RETRY_MAX=1"
)

launch_once() {
  local name="$1"
  local bot_log="$2"
  local report_log="$3"
  shift 3
  local -a extra_env=("$@")

  echo "[smoke] ${name} --once"
  env \
    "BOT_LOG_PATH=${bot_log}" \
    "BOT_REPORT_LOG_PATH=${report_log}" \
    "${COMMON_ENV[@]}" \
    "${extra_env[@]}" \
    python -m src.main --mode phase2 --once >/dev/null 2>&1
}

launch_bg() {
  local name="$1"
  local bot_log="$2"
  local report_log="$3"
  local out_log="$4"
  local pid_file="$5"
  shift 5
  local -a extra_env=("$@")

  echo "[run] ${name}"
  nohup env \
    "BOT_LOG_PATH=${bot_log}" \
    "BOT_REPORT_LOG_PATH=${report_log}" \
    "${COMMON_ENV[@]}" \
    "${extra_env[@]}" \
    python -m src.main --mode phase2 >"${out_log}" 2>&1 &
  local pid=$!
  echo "$pid" >"${pid_file}"
  echo "  pid=${pid}"
}

A_BOT="logs/bot_safe_a.jsonl"
A_REPORT="logs/reports_safe_a.jsonl"
A_OUT="logs/paper_safe_a.out"
A_PID="logs/paper_safe_a.pid"

B_BOT="logs/bot_safe_b_v22.jsonl"
B_REPORT="logs/reports_safe_b_v22.jsonl"
B_OUT="logs/paper_safe_b_v22.out"
B_PID="logs/paper_safe_b_v22.pid"

C_BOT="logs/bot_safe_c_v23shadow.jsonl"
C_REPORT="logs/reports_safe_c_v23shadow.jsonl"
C_OUT="logs/paper_safe_c_v23shadow.out"
C_PID="logs/paper_safe_c_v23shadow.pid"

if [[ -n "${BOT_SLACK_WEBHOOK_URL:-}" ]]; then
  A_SLACK=("BOT_SLACK_ENABLED=true" "BOT_SLACK_WEBHOOK_URL=${BOT_SLACK_WEBHOOK_URL}")
else
  echo "BOT_SLACK_WEBHOOK_URL is empty; V-A will run with Slack disabled."
  A_SLACK=("BOT_SLACK_ENABLED=false")
fi

# V-A: legacy + no sizer
launch_once "V-A" "$A_BOT" "$A_REPORT" \
  "BOT_PHASE2_ENGINE=legacy" \
  "BOT_SHADOW_MODE_ENABLED=false" \
  "BOT_POSITION_SIZER_ENABLED=false" \
  "${A_SLACK[@]}"

# V-B: legacy + v2.2 sizer
launch_once "V-B" "$B_BOT" "$B_REPORT" \
  "BOT_PHASE2_ENGINE=legacy" \
  "BOT_SHADOW_MODE_ENABLED=false" \
  "BOT_SLACK_ENABLED=false" \
  "${SIZER_ENV[@]}"

# V-C: shadow v2.3 + same v2.2 sizing params as V-B
launch_once "V-C" "$C_BOT" "$C_REPORT" \
  "BOT_PHASE2_ENGINE=shadow_v23" \
  "BOT_SHADOW_MODE_ENABLED=true" \
  "BOT_SLACK_ENABLED=false" \
  "BOT_SHADOW_LATENCY_LOGN_MU_MS=120" \
  "BOT_SHADOW_LATENCY_LOGN_SIGMA=0.6" \
  "BOT_SHADOW_TICK_EPSILON_MULT=1.0" \
  "BOT_SHADOW_P_FILL_WHEN_TOUCH=0.0" \
  "BOT_SHADOW_MATCH_SNAPSHOT_POLICY=nearest_or_next" \
  "${SIZER_ENV[@]}"

# Start sequence: A -> B -> C with 10-20s interval
launch_bg "V-A" "$A_BOT" "$A_REPORT" "$A_OUT" "$A_PID" \
  "BOT_PHASE2_ENGINE=legacy" \
  "BOT_SHADOW_MODE_ENABLED=false" \
  "BOT_POSITION_SIZER_ENABLED=false" \
  "${A_SLACK[@]}"

sleep 12

launch_bg "V-B" "$B_BOT" "$B_REPORT" "$B_OUT" "$B_PID" \
  "BOT_PHASE2_ENGINE=legacy" \
  "BOT_SHADOW_MODE_ENABLED=false" \
  "BOT_SLACK_ENABLED=false" \
  "${SIZER_ENV[@]}"

sleep 12

launch_bg "V-C" "$C_BOT" "$C_REPORT" "$C_OUT" "$C_PID" \
  "BOT_PHASE2_ENGINE=shadow_v23" \
  "BOT_SHADOW_MODE_ENABLED=true" \
  "BOT_SLACK_ENABLED=false" \
  "BOT_SHADOW_LATENCY_LOGN_MU_MS=120" \
  "BOT_SHADOW_LATENCY_LOGN_SIGMA=0.6" \
  "BOT_SHADOW_TICK_EPSILON_MULT=1.0" \
  "BOT_SHADOW_P_FILL_WHEN_TOUCH=0.0" \
  "BOT_SHADOW_MATCH_SNAPSHOT_POLICY=nearest_or_next" \
  "${SIZER_ENV[@]}"

python - <<'PY'
from __future__ import annotations
import json
import os
import time
from datetime import UTC, datetime

root = os.getcwd()
ab_day = os.getenv("AB_DAY", datetime.now(UTC).strftime("%Y-%m-%d"))
out_dir = os.path.join(root, "logs", f"ab_{ab_day}")
os.makedirs(out_dir, exist_ok=True)

rows = {
    "created_at_utc": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
    "window_start_ts": int(time.time()),
    "window_start_utc": datetime.now(UTC).strftime("%Y-%m-%d %H:%M:%S UTC"),
    "variants": {
        "V-A": {
            "pid_file": "logs/paper_safe_a.pid",
            "bot_log": "logs/bot_safe_a.jsonl",
            "report_log": "logs/reports_safe_a.jsonl",
            "out_log": "logs/paper_safe_a.out",
        },
        "V-B": {
            "pid_file": "logs/paper_safe_b_v22.pid",
            "bot_log": "logs/bot_safe_b_v22.jsonl",
            "report_log": "logs/reports_safe_b_v22.jsonl",
            "out_log": "logs/paper_safe_b_v22.out",
        },
        "V-C": {
            "pid_file": "logs/paper_safe_c_v23shadow.pid",
            "bot_log": "logs/bot_safe_c_v23shadow.jsonl",
            "report_log": "logs/reports_safe_c_v23shadow.jsonl",
            "out_log": "logs/paper_safe_c_v23shadow.out",
        },
    },
}

for key, meta in rows["variants"].items():
    pid_path = os.path.join(root, meta["pid_file"])
    try:
        with open(pid_path, "r", encoding="utf-8") as f:
            meta["pid"] = int(f.read().strip())
    except Exception:
        meta["pid"] = None

manifest = os.path.join(out_dir, "run_manifest.json")
with open(manifest, "w", encoding="utf-8") as f:
    json.dump(rows, f, ensure_ascii=False, indent=2)

print(json.dumps({"manifest": manifest, "variants": rows["variants"]}, ensure_ascii=False))
PY

echo "3-way paper started."
echo "Use scripts/paper_3way_health.sh and scripts/paper_3way_eval.sh for checks."
