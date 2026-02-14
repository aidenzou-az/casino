#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT_DIR"

python - <<'PY'
from __future__ import annotations
import json
import os
from collections import Counter

variants = {
    "V-A": {
        "pid_file": "logs/paper_safe_a.pid",
        "bot_log": "logs/bot_safe_a.jsonl",
    },
    "V-B": {
        "pid_file": "logs/paper_safe_b_v22.pid",
        "bot_log": "logs/bot_safe_b_v22.jsonl",
    },
    "V-C": {
        "pid_file": "logs/paper_safe_c_v23shadow.pid",
        "bot_log": "logs/bot_safe_c_v23shadow.jsonl",
    },
    "V-D": {
        "pid_file": "logs/paper_safe_d_legacycompat.pid",
        "bot_log": "logs/bot_safe_d_legacycompat.jsonl",
    },
}


def is_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
        return True
    except Exception:
        return False

for name, meta in variants.items():
    if not os.path.exists(meta["pid_file"]) and not os.path.exists(meta["bot_log"]):
        # Optional variant not provisioned.
        continue
    pid = None
    try:
        with open(meta["pid_file"], "r", encoding="utf-8") as f:
            pid = int(f.read().strip())
    except Exception:
        pass

    alive = bool(pid and is_alive(pid))

    counters = Counter()
    last_epoch_ts = None
    try:
        with open(meta["bot_log"], "r", encoding="utf-8") as f:
            for line in f:
                row = json.loads(line)
                evt = row.get("event_type")
                if evt == "runtime_crash":
                    counters["runtime_crash"] += 1
                if evt == "epoch":
                    last_epoch_ts = row.get("timestamps", last_epoch_ts)
                    reason = str(row.get("decision_reason") or "")
                    if reason.startswith("UNIT_ERROR"):
                        counters["unit_error"] += 1
                    if reason == "DISCOVERY_ERROR":
                        counters["discovery_error"] += 1
                    if str(row.get("decision") or "") == "SAFE_MODE":
                        counters["safe_mode"] += 1
    except FileNotFoundError:
        pass

    print(json.dumps({
        "variant": name,
        "pid": pid,
        "alive": alive,
        "runtime_crash": counters["runtime_crash"],
        "unit_error": counters["unit_error"],
        "discovery_error": counters["discovery_error"],
        "safe_mode": counters["safe_mode"],
        "last_epoch_ts": last_epoch_ts,
        "bot_log": meta["bot_log"],
    }, ensure_ascii=False))
PY
