from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ..pnl import PnLTracker


@dataclass(frozen=True)
class EvalMetrics:
    realized_pnl: float
    roi_on_cost: float
    max_drawdown: float
    settled_fills: int
    unit_error_count: int
    double_open_incident: int
    atomic_replace_violation: int


@dataclass(frozen=True)
class PromotionDecision:
    winner: str
    should_promote: bool
    reason: str
    champion: EvalMetrics
    challenger: EvalMetrics


def load_metrics(log_path: Path) -> EvalMetrics:
    tracker = PnLTracker()
    unit_error_count = 0
    double_open_incident = 0
    atomic_replace_violation = 0
    max_ts = 0
    equity_points: list[float] = []

    with log_path.open("r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                row = json.loads(line)
            except Exception:
                continue
            if row.get("event_type") != "epoch":
                continue
            ts = row.get("timestamps") or row.get("decision_ts") or row.get("ts") or 0
            if isinstance(ts, (int, float)):
                ts_i = int(ts // 1000) if ts > 10_000_000_000 else int(ts)
            else:
                ts_i = 0
            max_ts = max(max_ts, ts_i)
            reason = str(row.get("decision_reason") or "")
            if reason.startswith("UNIT_ERROR:"):
                unit_error_count += 1
            if str(row.get("execution_state") or "").upper() == "REPLACING" and len(row.get("execution_actions") or []) > 1:
                atomic_replace_violation += 1
            if row.get("epoch_has_confirmed_entry") and str(row.get("open_order_id") or "") and str(row.get("execution_state") or "").upper() == "POSTING":
                double_open_incident += 1
            tracker.ingest_tick(row, ts_i)

    tracker.settle_until(max_ts + 86400)
    overall = tracker.overall_report(now_ts=max_ts)

    # Approximate drawdown from settled fills sequence.
    equity = 0.0
    peak = 0.0
    max_dd = 0.0
    for fill in tracker._fills:
        if not fill.settled:
            continue
        equity += fill.pnl_net_usdc
        peak = max(peak, equity)
        dd = peak - equity
        max_dd = max(max_dd, dd)
        equity_points.append(equity)

    return EvalMetrics(
        realized_pnl=float(overall.get("realized_pnl") or 0.0),
        roi_on_cost=float(overall.get("roi_on_cost") or 0.0),
        max_drawdown=float(max_dd),
        settled_fills=int(overall.get("settled_fills") or 0),
        unit_error_count=unit_error_count,
        double_open_incident=double_open_incident,
        atomic_replace_violation=atomic_replace_violation,
    )


def compare_champion_challenger(
    *,
    champion_log: Path,
    challenger_log: Path,
    pnl_ratio_min: float,
    require_dd_improvement: bool,
) -> PromotionDecision:
    champion = load_metrics(champion_log)
    challenger = load_metrics(challenger_log)

    if challenger.unit_error_count > 0 or challenger.double_open_incident > 0 or challenger.atomic_replace_violation > 0:
        return PromotionDecision(
            winner="champion",
            should_promote=False,
            reason="challenger_failed_safety_constraints",
            champion=champion,
            challenger=challenger,
        )

    pnl_gate = challenger.realized_pnl > (champion.realized_pnl * pnl_ratio_min)
    dd_gate = (challenger.max_drawdown < champion.max_drawdown) if require_dd_improvement else True

    if pnl_gate and dd_gate:
        return PromotionDecision(
            winner="challenger",
            should_promote=True,
            reason="challenger_beats_champion",
            champion=champion,
            challenger=challenger,
        )
    return PromotionDecision(
        winner="champion",
        should_promote=False,
        reason="promotion_gate_not_met",
        champion=champion,
        challenger=challenger,
    )


def decision_to_json(decision: PromotionDecision) -> dict[str, Any]:
    return {
        "winner": decision.winner,
        "should_promote": decision.should_promote,
        "reason": decision.reason,
        "champion": decision.champion.__dict__,
        "challenger": decision.challenger.__dict__,
    }

