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
    fill_rate: float
    enter_rate: float
    safe_mode_rate: float
    qexec_finite_rate: float
    ticks: int


@dataclass(frozen=True)
class PromotionDecision:
    winner: str
    should_promote: bool
    reason: str
    champion: EvalMetrics
    challenger: EvalMetrics


@dataclass(frozen=True)
class StageEvalResult:
    stage: str
    pass_bool: bool
    reason: str
    metrics_champion: EvalMetrics
    metrics_challenger: EvalMetrics
    window_start: int
    window_end: int


def load_metrics(
    log_path: Path,
    *,
    window_start_ts: int | None = None,
    window_end_ts: int | None = None,
) -> EvalMetrics:
    tracker = PnLTracker()
    unit_error_count = 0
    double_open_incident = 0
    atomic_replace_violation = 0
    max_ts = 0
    tick_count = 0
    enter_count = 0
    safe_mode_count = 0
    fill_count = 0
    qexec_finite_count = 0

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

            if window_start_ts is not None and ts_i < window_start_ts:
                continue
            if window_end_ts is not None and ts_i >= window_end_ts:
                continue

            max_ts = max(max_ts, ts_i)
            tick_count += 1

            decision = str(row.get("decision") or "")
            if decision in {"ENTER_UP", "ENTER_DOWN"}:
                enter_count += 1
                qexec = row.get("q_exec_final")
                if qexec is None:
                    qexec = row.get("Q_exec_size")
                try:
                    q_val = float(qexec)
                    if q_val == q_val and abs(q_val) != float("inf"):
                        qexec_finite_count += 1
                except (TypeError, ValueError):
                    pass
            if decision == "SAFE_MODE":
                safe_mode_count += 1

            reason = str(row.get("decision_reason") or "")
            if reason.startswith("UNIT_ERROR:"):
                unit_error_count += 1
            if str(row.get("execution_state") or "").upper() == "REPLACING" and len(row.get("execution_actions") or []) > 1:
                atomic_replace_violation += 1
            if row.get("epoch_has_confirmed_entry") and str(row.get("open_order_id") or "") and str(row.get("execution_state") or "").upper() == "POSTING":
                double_open_incident += 1
            actions = row.get("execution_actions")
            if isinstance(actions, list):
                for action in actions:
                    if isinstance(action, dict) and str(action.get("action") or "").lower() == "fill":
                        fill_count += 1
            tracker.ingest_tick(row, ts_i)

    tracker.settle_until(max_ts + 86400 if max_ts > 0 else 0)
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

    fill_rate = (fill_count / enter_count) if enter_count > 0 else 0.0
    enter_rate = (enter_count / tick_count) if tick_count > 0 else 0.0
    safe_mode_rate = (safe_mode_count / tick_count) if tick_count > 0 else 0.0
    qexec_finite_rate = (qexec_finite_count / enter_count) if enter_count > 0 else 0.0

    return EvalMetrics(
        realized_pnl=float(overall.get("realized_pnl") or 0.0),
        roi_on_cost=float(overall.get("roi_on_cost") or 0.0),
        max_drawdown=float(max_dd),
        settled_fills=int(overall.get("settled_fills") or 0),
        unit_error_count=unit_error_count,
        double_open_incident=double_open_incident,
        atomic_replace_violation=atomic_replace_violation,
        fill_rate=fill_rate,
        enter_rate=enter_rate,
        safe_mode_rate=safe_mode_rate,
        qexec_finite_rate=qexec_finite_rate,
        ticks=tick_count,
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


def evaluate_stage_gate(
    *,
    stage: str,
    champion_log: Path,
    challenger_log: Path,
    window_start_ts: int,
    window_end_ts: int,
    pnl_ratio_min: float,
    dd_tolerance_ratio: float,
    fill_rate_floor_ratio: float,
    enforce_safety: bool,
) -> StageEvalResult:
    champion = load_metrics(
        champion_log,
        window_start_ts=window_start_ts,
        window_end_ts=window_end_ts,
    )
    challenger = load_metrics(
        challenger_log,
        window_start_ts=window_start_ts,
        window_end_ts=window_end_ts,
    )

    if enforce_safety:
        if (
            challenger.unit_error_count > 0
            or challenger.double_open_incident > 0
            or challenger.atomic_replace_violation > 0
        ):
            return StageEvalResult(
                stage=stage,
                pass_bool=False,
                reason="safety_constraint_failed",
                metrics_champion=champion,
                metrics_challenger=challenger,
                window_start=window_start_ts,
                window_end=window_end_ts,
            )

    pnl_gate = challenger.realized_pnl >= (champion.realized_pnl * pnl_ratio_min)
    dd_gate = challenger.max_drawdown <= (champion.max_drawdown * dd_tolerance_ratio)
    fill_gate = challenger.fill_rate >= (champion.fill_rate * fill_rate_floor_ratio)

    if pnl_gate and dd_gate and fill_gate:
        return StageEvalResult(
            stage=stage,
            pass_bool=True,
            reason="gate_passed",
            metrics_champion=champion,
            metrics_challenger=challenger,
            window_start=window_start_ts,
            window_end=window_end_ts,
        )

    fail_reasons: list[str] = []
    if not pnl_gate:
        fail_reasons.append("pnl_noninferior_failed")
    if not dd_gate:
        fail_reasons.append("drawdown_tolerance_failed")
    if not fill_gate:
        fail_reasons.append("fill_rate_floor_failed")
    return StageEvalResult(
        stage=stage,
        pass_bool=False,
        reason="|".join(fail_reasons) if fail_reasons else "gate_failed",
        metrics_champion=champion,
        metrics_challenger=challenger,
        window_start=window_start_ts,
        window_end=window_end_ts,
    )


def evaluate_stage15_sanity(
    *,
    champion_log: Path,
    challenger_log: Path,
    window_start_ts: int,
    window_end_ts: int,
    pnl_floor_ratio: float,
) -> StageEvalResult:
    champion = load_metrics(
        champion_log,
        window_start_ts=window_start_ts,
        window_end_ts=window_end_ts,
    )
    challenger = load_metrics(
        challenger_log,
        window_start_ts=window_start_ts,
        window_end_ts=window_end_ts,
    )
    if challenger.unit_error_count > 0:
        reason = "unit_error_fuse"
        passed = False
    elif challenger.double_open_incident > 0 or challenger.atomic_replace_violation > 0:
        reason = "state_safety_fuse"
        passed = False
    elif challenger.qexec_finite_rate < 0.99:
        reason = "qexec_finite_fuse"
        passed = False
    elif challenger.safe_mode_rate > 0.40 and challenger.enter_rate < 0.05:
        reason = "safe_mode_enter_rate_fuse"
        passed = False
    elif challenger.realized_pnl < (champion.realized_pnl * pnl_floor_ratio):
        reason = "pnl_floor_fuse"
        passed = False
    else:
        reason = "sanity_passed"
        passed = True
    return StageEvalResult(
        stage="stage1_5_legacy_sanity",
        pass_bool=passed,
        reason=reason,
        metrics_champion=champion,
        metrics_challenger=challenger,
        window_start=window_start_ts,
        window_end=window_end_ts,
    )


def decision_to_json(decision: PromotionDecision) -> dict[str, Any]:
    return {
        "winner": decision.winner,
        "should_promote": decision.should_promote,
        "reason": decision.reason,
        "champion": decision.champion.__dict__,
        "challenger": decision.challenger.__dict__,
    }


def stage_result_to_json(result: StageEvalResult) -> dict[str, Any]:
    return {
        "stage": result.stage,
        "pass_bool": result.pass_bool,
        "reason": result.reason,
        "window_start": result.window_start,
        "window_end": result.window_end,
        "metrics_champion": result.metrics_champion.__dict__,
        "metrics_challenger": result.metrics_challenger.__dict__,
    }
