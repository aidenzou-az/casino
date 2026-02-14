#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT_DIR"

AB_DAY="${AB_DAY:-$(date -u +%F)}"
AB_DIR="$ROOT_DIR/logs/ab_${AB_DAY}"
mkdir -p "$AB_DIR"

python - <<'PY'
from __future__ import annotations

import itertools
import json
import os
import subprocess
from dataclasses import dataclass
from pathlib import Path

ab_day = os.getenv("AB_DAY")
if not ab_day:
    from datetime import UTC, datetime

    ab_day = datetime.now(UTC).strftime("%Y-%m-%d")

root = Path(os.getcwd())
ab_dir = root / "logs" / f"ab_{ab_day}"
ab_dir.mkdir(parents=True, exist_ok=True)

variants_all = {
    "V-A": {"log": "logs/bot_safe_a.jsonl", "snap": "snapshot_safe_a"},
    "V-B": {"log": "logs/bot_safe_b_v22.jsonl", "snap": "snapshot_safe_b_v22"},
    "V-C": {"log": "logs/bot_safe_c_v23shadow.jsonl", "snap": "snapshot_safe_c_v23shadow"},
    "V-D": {"log": "logs/bot_safe_d_legacycompat.jsonl", "snap": "snapshot_safe_d_legacycompat"},
}

available: dict[str, dict[str, str]] = {}
for name, meta in variants_all.items():
    log_path = root / meta["log"]
    if log_path.exists():
        available[name] = meta

if len(available) < 2:
    raise SystemExit(f"Need at least two available variants, got {list(available)}")

for name, meta in available.items():
    log_path = root / meta["log"]
    out_json = ab_dir / f"{meta['snap']}.json"
    out_md = ab_dir / f"{meta['snap']}.md"
    subprocess.run(
        [
            "python",
            "-m",
            "src.pnl_reporter",
            "snapshot",
            "--bot-log",
            str(log_path),
            "--out",
            str(out_json),
            "--md",
            str(out_md),
        ],
        check=True,
    )

for left, right in itertools.combinations(sorted(available.keys()), 2):
    left_log = root / available[left]["log"]
    right_log = root / available[right]["log"]
    out_json = ab_dir / f"compare_{left.lower()}_vs_{right.lower()}.json"
    out_md = ab_dir / f"compare_{left.lower()}_vs_{right.lower()}.md"
    subprocess.run(
        [
            "python",
            "-m",
            "src.pnl_reporter",
            "compare",
            "--left",
            str(left_log),
            "--right",
            str(right_log),
            "--out",
            str(out_json),
            "--md",
            str(out_md),
        ],
        check=True,
    )


@dataclass
class EvalRow:
    name: str
    log_path: str
    snap_path: str
    settled_fills: int
    realized_pnl: float
    roi_on_cost: float
    win_rate: float
    safe_mode_events: int
    unresolved_cost: float
    gross_cost: float
    unresolved_limit: float
    missing_meta_fills: int
    unit_error_count: int
    double_open_incident: int
    atomic_replace_violation: int
    hard_pass: bool
    hard_fail_reasons: list[str]


def count_log_metrics(path: Path) -> dict[str, int]:
    out = {
        "unit_error_count": 0,
        "safe_mode_events": 0,
        "double_open_incident": 0,
        "atomic_replace_violation": 0,
    }
    with path.open("r", encoding="utf-8") as f:
        for line in f:
            row = json.loads(line)
            if row.get("event_type") != "epoch":
                continue
            decision = str(row.get("decision") or "")
            if decision == "SAFE_MODE":
                out["safe_mode_events"] += 1

            reason = str(row.get("decision_reason") or "")
            safe_reason = str(row.get("safe_mode_reason") or "")
            blob = f"{reason} | {safe_reason}"

            if reason.startswith("UNIT_ERROR"):
                out["unit_error_count"] += 1
            if "DOUBLE_OPEN" in blob:
                out["double_open_incident"] += 1
            if "ATOMIC_REPLACE_VIOLATION" in blob:
                out["atomic_replace_violation"] += 1
    return out


def load_eval(name: str, log_path: Path, snap_path: Path, min_settled_fills: int) -> EvalRow:
    with snap_path.open("r", encoding="utf-8") as f:
        snap = json.load(f)
    overall = snap.get("overall", {})
    metrics = count_log_metrics(log_path)

    realized_pnl = float(overall.get("realized_pnl") or 0.0)
    roi_on_cost = float(overall.get("roi_on_cost") or 0.0)
    win_rate = float(overall.get("win_rate") or 0.0)
    settled_fills = int(overall.get("settled_fills") or 0)
    unresolved_cost = float(overall.get("unresolved_cost") or 0.0)
    gross_cost = float(overall.get("gross_cost") or 0.0)
    unresolved_limit = min(10.0, gross_cost * 0.15)
    missing_meta_fills = int(overall.get("missing_meta_fills") or 0)

    hard_fail_reasons: list[str] = []
    if metrics["unit_error_count"] != 0:
        hard_fail_reasons.append(f"unit_error_count={metrics['unit_error_count']}")
    if missing_meta_fills != 0:
        hard_fail_reasons.append(f"missing_meta_fills={missing_meta_fills}")
    if metrics["double_open_incident"] != 0:
        hard_fail_reasons.append(f"double_open_incident={metrics['double_open_incident']}")
    if metrics["atomic_replace_violation"] != 0:
        hard_fail_reasons.append(f"atomic_replace_violation={metrics['atomic_replace_violation']}")
    if unresolved_cost > unresolved_limit + 1e-9:
        hard_fail_reasons.append(
            f"unresolved_cost={unresolved_cost:.4f} > limit={unresolved_limit:.4f}"
        )
    if settled_fills < min_settled_fills:
        hard_fail_reasons.append(
            f"settled_fills={settled_fills} < min_settled_fills={min_settled_fills}"
        )

    return EvalRow(
        name=name,
        log_path=str(log_path),
        snap_path=str(snap_path),
        settled_fills=settled_fills,
        realized_pnl=realized_pnl,
        roi_on_cost=roi_on_cost,
        win_rate=win_rate,
        safe_mode_events=metrics["safe_mode_events"],
        unresolved_cost=unresolved_cost,
        gross_cost=gross_cost,
        unresolved_limit=unresolved_limit,
        missing_meta_fills=missing_meta_fills,
        unit_error_count=metrics["unit_error_count"],
        double_open_incident=metrics["double_open_incident"],
        atomic_replace_violation=metrics["atomic_replace_violation"],
        hard_pass=(len(hard_fail_reasons) == 0),
        hard_fail_reasons=hard_fail_reasons,
    )


rows: list[EvalRow] = []
min_settled_fills = int(os.getenv("WINNER_MIN_SETTLED_FILLS", "12"))
for name in sorted(available.keys()):
    meta = available[name]
    rows.append(
        load_eval(
            name=name,
            log_path=root / meta["log"],
            snap_path=ab_dir / f"{meta['snap']}.json",
            min_settled_fills=min_settled_fills,
        )
    )

ranked = sorted(
    rows,
    key=lambda r: (
        0 if r.hard_pass else 1,
        -r.realized_pnl,
        -r.roi_on_cost,
        -r.win_rate,
        r.safe_mode_events,
    ),
)
winner = ranked[0]

result = {
    "ab_day": ab_day,
    "min_settled_fills": min_settled_fills,
    "available_variants": [r.name for r in rows],
    "winner": winner.name,
    "ranking": [
        {
            "name": r.name,
            "hard_pass": r.hard_pass,
            "hard_fail_reasons": r.hard_fail_reasons,
            "realized_pnl": r.realized_pnl,
            "roi_on_cost": r.roi_on_cost,
            "win_rate": r.win_rate,
            "settled_fills": r.settled_fills,
            "safe_mode_events": r.safe_mode_events,
            "unit_error_count": r.unit_error_count,
            "missing_meta_fills": r.missing_meta_fills,
            "double_open_incident": r.double_open_incident,
            "atomic_replace_violation": r.atomic_replace_violation,
            "unresolved_cost": r.unresolved_cost,
            "unresolved_limit": r.unresolved_limit,
            "log_path": r.log_path,
            "snapshot_path": r.snap_path,
        }
        for r in ranked
    ],
}

json_path = ab_dir / "winner_decision.json"
json_path.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

md_lines = [
    f"# Winner Decision ({ab_day})",
    "",
    f"Winner: **{winner.name}**",
    "",
    f"Available variants: {', '.join([r.name for r in rows])}",
    "",
    "## Ranking",
]
for r in ranked:
    md_lines.extend(
        [
            f"- {r.name}: hard_pass={r.hard_pass}, realized_pnl={r.realized_pnl:.6f}, "
            f"roi={r.roi_on_cost:.6f}, win_rate={r.win_rate:.6f}, settled={r.settled_fills}, safe_mode={r.safe_mode_events}",
            f"  - hard_fail_reasons: {', '.join(r.hard_fail_reasons) if r.hard_fail_reasons else '-'}",
            f"  - unresolved_cost: {r.unresolved_cost:.4f} (limit {r.unresolved_limit:.4f})",
            f"  - log: {r.log_path}",
            f"  - snapshot: {r.snap_path}",
        ]
    )

md_path = ab_dir / "winner_decision.md"
md_path.write_text("\n".join(md_lines) + "\n", encoding="utf-8")

print(
    json.dumps(
        {
            "winner": winner.name,
            "winner_decision_json": str(json_path),
            "winner_decision_md": str(md_path),
            "available_variants": [r.name for r in rows],
        },
        ensure_ascii=False,
    )
)
PY

echo "evaluation done at: $AB_DIR"
