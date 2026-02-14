#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT_DIR"

AB_DAY="${AB_DAY:-$(date -u +%F)}"
AB_DIR="$ROOT_DIR/logs/ab_${AB_DAY}"
MANIFEST="$AB_DIR/run_manifest.json"
CHECKPOINT_DIR="$AB_DIR/checkpoints"
mkdir -p "$CHECKPOINT_DIR"

echo $$ > "$ROOT_DIR/logs/paper_checkpoint_monitor.pid"

echo "[$(date -u '+%Y-%m-%d %H:%M:%S UTC')] checkpoint monitor started for AB_DAY=${AB_DAY}" | tee -a "$CHECKPOINT_DIR/monitor.log"

if [[ ! -f "$MANIFEST" ]]; then
  echo "run manifest not found: $MANIFEST" | tee -a "$CHECKPOINT_DIR/monitor.log"
  exit 1
fi

WINDOW_START_TS="$(python - <<PY
import json
p='${MANIFEST}'
with open(p,'r',encoding='utf-8') as f:
    m=json.load(f)
print(int(m['window_start_ts']))
PY
)"

run_checkpoint() {
  local hours="$1"
  local label="tplus${hours}h"
  local target_ts=$((WINDOW_START_TS + hours * 3600))
  local now_ts
  now_ts="$(date -u +%s)"

  if (( now_ts < target_ts )); then
    local wait_s=$((target_ts - now_ts))
    echo "[$(date -u '+%Y-%m-%d %H:%M:%S UTC')] waiting ${wait_s}s for ${label}" | tee -a "$CHECKPOINT_DIR/monitor.log"
    sleep "$wait_s"
  else
    echo "[$(date -u '+%Y-%m-%d %H:%M:%S UTC')] ${label} target already passed; running now" | tee -a "$CHECKPOINT_DIR/monitor.log"
  fi

  local health_file="$CHECKPOINT_DIR/health_${label}.jsonl"
  local eval_log="$CHECKPOINT_DIR/eval_${label}.log"

  ./scripts/paper_3way_health.sh > "$health_file"
  AB_DAY="$AB_DAY" ./scripts/paper_3way_eval.sh > "$eval_log" 2>&1

  AB_DIR="$AB_DIR" CHECKPOINT_DIR="$CHECKPOINT_DIR" LABEL="$label" HOURS="$hours" WINDOW_START_TS="$WINDOW_START_TS" python - <<'PY'
from __future__ import annotations

import json
import os
from datetime import UTC, datetime
from pathlib import Path

ab_dir = Path(os.environ['AB_DIR'])
checkpoint_dir = Path(os.environ['CHECKPOINT_DIR'])
label = os.environ['LABEL']
hours = int(os.environ['HOURS'])
window_start_ts = int(os.environ['WINDOW_START_TS'])

variant_to_snap = {
    'V-A': 'snapshot_safe_a.json',
    'V-B': 'snapshot_safe_b_v22.json',
    'V-C': 'snapshot_safe_c_v23shadow.json',
    'V-D': 'snapshot_safe_d_legacycompat.json',
}

health_rows = []
with (checkpoint_dir / f'health_{label}.jsonl').open('r', encoding='utf-8') as f:
    for line in f:
        line = line.strip()
        if not line:
            continue
        health_rows.append(json.loads(line))

winner = None
available_variants = []
winner_path = ab_dir / 'winner_decision.json'
if winner_path.exists():
    with winner_path.open('r', encoding='utf-8') as f:
        w = json.load(f)
    winner = w.get('winner')
    available_variants = list(w.get('available_variants') or [])

if not available_variants:
    available_variants = [row.get('variant') for row in health_rows if row.get('variant')]

pnl_rows = {}
for name in available_variants:
    snap_name = variant_to_snap.get(name)
    if not snap_name:
        continue
    snap_path = ab_dir / snap_name
    if not snap_path.exists():
        continue
    with snap_path.open('r', encoding='utf-8') as f:
        snap = json.load(f)
    overall = snap.get('overall', {})
    pnl_rows[name] = {
        'settled_fills': int(overall.get('settled_fills') or 0),
        'wins': int(overall.get('wins') or 0),
        'losses': int(overall.get('losses') or 0),
        'win_rate': float(overall.get('win_rate') or 0.0),
        'realized_pnl': float(overall.get('realized_pnl') or 0.0),
        'roi_on_cost': float(overall.get('roi_on_cost') or 0.0),
        'gross_cost': float(overall.get('gross_cost') or 0.0),
        'unresolved_fills': int(overall.get('unresolved_fills') or 0),
        'unresolved_cost': float(overall.get('unresolved_cost') or 0.0),
        'missing_meta_fills': int(overall.get('missing_meta_fills') or 0),
    }

health_map = {row.get('variant'): row for row in health_rows}

summary = {
    'label': label,
    'hours': hours,
    'generated_at_utc': datetime.now(UTC).strftime('%Y-%m-%d %H:%M:%S UTC'),
    'window_start_utc': datetime.fromtimestamp(window_start_ts, tz=UTC).strftime('%Y-%m-%d %H:%M:%S UTC'),
    'winner_now': winner,
    'available_variants': available_variants,
    'variants': {},
}

for name in available_variants:
    h = health_map.get(name, {})
    p = pnl_rows.get(name, {
        'settled_fills': 0,
        'wins': 0,
        'losses': 0,
        'win_rate': 0.0,
        'realized_pnl': 0.0,
        'roi_on_cost': 0.0,
        'gross_cost': 0.0,
        'unresolved_fills': 0,
        'unresolved_cost': 0.0,
        'missing_meta_fills': 0,
    })
    summary['variants'][name] = {
        'alive': bool(h.get('alive', False)),
        'runtime_crash': int(h.get('runtime_crash') or 0),
        'unit_error': int(h.get('unit_error') or 0),
        'discovery_error': int(h.get('discovery_error') or 0),
        'safe_mode': int(h.get('safe_mode') or 0),
        **p,
    }

summary_json_path = checkpoint_dir / f'summary_{label}.json'
summary_json_path.write_text(json.dumps(summary, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')

md_lines = [
    f"# Checkpoint {label}",
    '',
    f"- Generated: {summary['generated_at_utc']}",
    f"- Window start: {summary['window_start_utc']}",
    f"- Current winner rule output: **{winner or 'N/A'}**",
    f"- Variants: {', '.join(available_variants) if available_variants else '-'}",
    '',
    '## Health + PnL (side-by-side)',
    '',
    '| Variant | Alive | Crash | UnitErr | DiscErr | SafeMode | Settled | WinRate | RealizedPnL | ROI | UnresolvedCost |',
    '|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|',
]

for name in available_variants:
    v = summary['variants'][name]
    md_lines.append(
        f"| {name} | {str(v['alive']).lower()} | {v['runtime_crash']} | {v['unit_error']} | {v['discovery_error']} | {v['safe_mode']} | {v['settled_fills']} | {v['win_rate']:.4f} | {v['realized_pnl']:.6f} | {v['roi_on_cost']:.6f} | {v['unresolved_cost']:.4f} |"
    )

md_lines.extend([
    '',
    '## Artifacts',
    f"- health: `{(checkpoint_dir / f'health_{label}.jsonl').as_posix()}`",
    f"- eval log: `{(checkpoint_dir / f'eval_{label}.log').as_posix()}`",
    f"- winner: `{(ab_dir / 'winner_decision.json').as_posix()}`",
])

for name in available_variants:
    snap_name = variant_to_snap.get(name)
    if snap_name:
        md_lines.append(f"- {name} snapshot: `{(ab_dir / snap_name).as_posix()}`")

summary_md_path = checkpoint_dir / f'summary_{label}.md'
summary_md_path.write_text('\n'.join(md_lines) + '\n', encoding='utf-8')

print(json.dumps({
    'summary_json': summary_json_path.as_posix(),
    'summary_md': summary_md_path.as_posix(),
    'winner_now': winner,
    'available_variants': available_variants,
}, ensure_ascii=False))
PY

  echo "[$(date -u '+%Y-%m-%d %H:%M:%S UTC')] checkpoint ${label} done" | tee -a "$CHECKPOINT_DIR/monitor.log"
}

run_checkpoint 2
run_checkpoint 12

echo "[$(date -u '+%Y-%m-%d %H:%M:%S UTC')] checkpoint monitor finished" | tee -a "$CHECKPOINT_DIR/monitor.log"
