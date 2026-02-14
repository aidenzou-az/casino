#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT_DIR"

PROFILES_PATH="${BOT_MULTI_PROFILES_PATH:-configs/paper_profiles.json}"
PID_FILE="logs/paper_multi.pid"

python - <<'PY'
from __future__ import annotations

import json
import os
from collections import Counter
from pathlib import Path


def pctile(values: list[float], p: float) -> float | None:
    if not values:
        return None
    vv = sorted(values)
    if len(vv) == 1:
        return vv[0]
    pos = max(0.0, min(1.0, p / 100.0)) * (len(vv) - 1)
    lo = int(pos)
    hi = min(len(vv) - 1, lo + 1)
    w = pos - lo
    return vv[lo] * (1.0 - w) + vv[hi] * w


def is_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
        return True
    except Exception:
        return False


root = Path(os.getcwd())
profiles = root / os.getenv("BOT_MULTI_PROFILES_PATH", "configs/paper_profiles.json")
pid_file = root / "logs/paper_multi.pid"

multi_pid = None
alive = False
if pid_file.exists():
    try:
        multi_pid = int(pid_file.read_text(encoding="utf-8").strip())
        alive = is_alive(multi_pid)
    except Exception:
        multi_pid = None

payload = json.loads(profiles.read_text(encoding="utf-8"))
rows = payload.get("strategies") if isinstance(payload, dict) else []

for row in rows if isinstance(rows, list) else []:
    if not isinstance(row, dict):
        continue
    sid = str(row.get("strategy_id") or "").strip()
    if not sid:
        continue

    log_path = root / str(row.get("log_path") or "")
    counters = Counter()
    drops = 0
    current_drop_streak = 0
    max_drop_streak = 0
    queue_depths: list[float] = []
    consume_latencies: list[float] = []
    staleness_values: list[float] = []

    if log_path.exists():
        for line in log_path.read_text(encoding="utf-8").splitlines():
            try:
                evt = json.loads(line)
            except Exception:
                continue
            if evt.get("event_type") == "runtime_crash":
                counters["runtime_crash"] += 1
            if evt.get("event_type") != "epoch":
                continue

            counters["ticks"] += 1
            reason = str(evt.get("decision_reason") or "")
            if reason.startswith("UNIT_ERROR"):
                counters["unit_error"] += 1
            if reason == "DISCOVERY_ERROR":
                counters["discovery_error"] += 1
            if str(evt.get("decision") or "") == "SAFE_MODE":
                counters["safe_mode"] += 1
            if bool(evt.get("timed_out")):
                counters["timed_out"] += 1

            dropped = int(evt.get("dropped_oldest_this_tick") or 0)
            if dropped > 0:
                drops += dropped
                current_drop_streak += 1
                if current_drop_streak > max_drop_streak:
                    max_drop_streak = current_drop_streak
            else:
                current_drop_streak = 0

            qd = evt.get("queue_depth_after")
            if isinstance(qd, (float, int)):
                queue_depths.append(float(qd))

            lat = evt.get("consume_latency_ms")
            if isinstance(lat, (float, int)):
                consume_latencies.append(float(lat))

            st = evt.get("staleness_ms")
            if isinstance(st, (float, int)):
                staleness_values.append(float(st))

    ticks = max(0, counters["ticks"])
    drop_rate = (drops / ticks) if ticks > 0 else 0.0
    out = {
        "variant": sid,
        "pid": multi_pid,
        "alive": alive,
        "runtime_crash": counters["runtime_crash"],
        "unit_error": counters["unit_error"],
        "discovery_error": counters["discovery_error"],
        "safe_mode": counters["safe_mode"],
        "timed_out": counters["timed_out"],
        "ticks": ticks,
        "drop_total": drops,
        "drop_rate": drop_rate,
        "max_consecutive_drop": max_drop_streak,
        "queue_depth_p95": pctile(queue_depths, 95.0),
        "consume_latency_p95": pctile(consume_latencies, 95.0),
        "staleness_p95_ms": pctile(staleness_values, 95.0),
        "comparability_degraded": (drops > 0 or counters["timed_out"] > 0),
        "bot_log": str(log_path.relative_to(root)) if log_path.exists() else str(log_path),
    }
    print(json.dumps(out, ensure_ascii=False))
PY
