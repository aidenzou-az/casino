#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT_DIR"

PID_FILE="logs/paper_multi.pid"
OUT_LOG="logs/paper_multi.out"
PROFILES_PATH="${BOT_MULTI_PROFILES_PATH:-configs/paper_profiles.json}"
AB_DAY="${AB_DAY:-$(date -u +%F)}"
AB_DIR="$ROOT_DIR/logs/ab_${AB_DAY}"
mkdir -p "$AB_DIR"

if [[ -f "$PID_FILE" ]]; then
  pid="$(cat "$PID_FILE" || true)"
  if [[ -n "$pid" ]] && ps -p "$pid" >/dev/null 2>&1; then
    echo "multi paper already running pid=$pid"
    exit 0
  fi
fi

if [[ ! -f "$PROFILES_PATH" ]]; then
  echo "profiles file not found: $PROFILES_PATH"
  exit 1
fi

echo "[smoke] multi runner --once"
env \
  BOT_MODE=phase2 \
  BOT_MULTI_STRATEGY_ENABLED=true \
  BOT_MULTI_PROFILES_PATH="$PROFILES_PATH" \
  BOT_COLLECTOR_LOG_PATH=logs/collector_shared.jsonl \
  python -m src.main --mode phase2 --once >/dev/null 2>&1

echo "[run] multi runner"
nohup env \
  BOT_MODE=phase2 \
  BOT_MULTI_STRATEGY_ENABLED=true \
  BOT_MULTI_PROFILES_PATH="$PROFILES_PATH" \
  BOT_COLLECTOR_LOG_PATH=logs/collector_shared.jsonl \
  python -m src.main --mode phase2 >"$OUT_LOG" 2>&1 &

pid=$!
echo "$pid" > "$PID_FILE"
echo "started pid=$pid"

python - <<'PY'
from __future__ import annotations
import json
import os
import time
from datetime import UTC, datetime
from pathlib import Path

root = Path(os.getcwd())
ab_day = os.getenv("AB_DAY", datetime.now(UTC).strftime("%Y-%m-%d"))
ab_dir = root / "logs" / f"ab_{ab_day}"
ab_dir.mkdir(parents=True, exist_ok=True)
profiles_path = Path(os.getenv("BOT_MULTI_PROFILES_PATH", "configs/paper_profiles.json"))
payload = json.loads(profiles_path.read_text(encoding="utf-8"))
strategies = payload.get("strategies") if isinstance(payload, dict) else []

manifest = {
    "created_at_utc": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
    "window_start_ts": int(time.time()),
    "window_start_utc": datetime.now(UTC).strftime("%Y-%m-%d %H:%M:%S UTC"),
    "profiles_path": str(profiles_path),
    "collector_log": "logs/collector_shared.jsonl",
    "multi_pid_file": "logs/paper_multi.pid",
    "variants": {},
}
for row in strategies if isinstance(strategies, list) else []:
    if not isinstance(row, dict):
        continue
    sid = str(row.get("strategy_id") or "").strip()
    if not sid:
        continue
    manifest["variants"][sid] = {
        "bot_log": row.get("log_path"),
        "report_log": row.get("report_log_path"),
        "phase2_engine": row.get("phase2_engine"),
        "position_sizer_enabled": row.get("position_sizer_enabled"),
        "slack_enabled": row.get("slack_enabled"),
    }

path = ab_dir / "run_manifest.json"
path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
print(json.dumps({"manifest": str(path), "variants": list(manifest["variants"])}, ensure_ascii=False))
PY


echo "multi paper started"
echo "health: scripts/paper_multi_health.sh"
