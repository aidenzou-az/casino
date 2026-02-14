from __future__ import annotations

import math
from collections import Counter
from dataclasses import asdict
from typing import Any

from ..decision import DecisionInputs, DecisionOutcome, evaluate_entry
from .types import ParamSet, ReplayMetrics, ReplayTick


def parse_replay_tick(row: dict[str, Any]) -> ReplayTick | None:
    required = (
        "timestamps",
        "strike",
        "P_now",
        "m",
        "sigma_used",
        "b",
        "drawdown_from_high_5m",
        "bounce_from_low_5m",
    )
    for key in required:
        if key not in row or row.get(key) is None:
            return None

    ts = _to_int(row.get("timestamps"))
    strike = _to_finite_float(row.get("strike"))
    p_now = _to_finite_float(row.get("P_now"))
    m = _to_finite_float(row.get("m"))
    sigma_used = _to_finite_float(row.get("sigma_used"))
    slope_b = _to_finite_float(row.get("b"))
    dd = _to_finite_float(row.get("drawdown_from_high_5m"))
    bb = _to_finite_float(row.get("bounce_from_low_5m"))
    if None in (ts, strike, p_now, m, sigma_used, slope_b, dd, bb):
        return None

    spread_dir = _to_float_allow_inf(row.get("Spread"), default=math.inf)
    q_exec_dir = _to_float_allow_inf(row.get("Q_exec_size"), default=math.inf)
    slip_dir = _to_float_allow_inf(row.get("Est_Slippage"), default=math.inf)

    spread_up = _to_float_allow_inf(row.get("spread_up"), default=spread_dir)
    spread_down = _to_float_allow_inf(row.get("spread_down"), default=spread_dir)
    q_exec_up = _to_float_allow_inf(row.get("q_exec_up"), default=q_exec_dir)
    q_exec_down = _to_float_allow_inf(row.get("q_exec_down"), default=q_exec_dir)
    slippage_up = _to_float_allow_inf(row.get("est_slippage_up"), default=slip_dir)
    slippage_down = _to_float_allow_inf(row.get("est_slippage_down"), default=slip_dir)

    actions_raw = row.get("execution_actions")
    actions: list[dict] = []
    if isinstance(actions_raw, list):
        for item in actions_raw:
            if isinstance(item, dict):
                actions.append(item)

    return ReplayTick(
        ts=ts,
        strike=strike,
        p_now=p_now,
        m=m,
        sigma_used=sigma_used,
        slope_b=slope_b,
        drawdown_from_high_5m=dd,
        bounce_from_low_5m=bb,
        spread_up=spread_up,
        spread_down=spread_down,
        q_exec_up=q_exec_up,
        q_exec_down=q_exec_down,
        est_slippage_up=slippage_up,
        est_slippage_down=slippage_down,
        logged_decision=_to_text(row.get("decision")),
        logged_reason=_to_text(row.get("decision_reason")),
        logged_execution_actions=actions,
    )


def replay_with_params(ticks: list[ReplayTick], params: ParamSet) -> tuple[ReplayMetrics, list[DecisionOutcome]]:
    outcomes: list[DecisionOutcome] = []
    decision_counts: Counter[str] = Counter()
    blockers: Counter[str] = Counter()

    enters = 0
    fills = 0
    cancels = 0
    replaces = 0
    safe_modes = 0
    unit_errors = 0

    finite_q_exec_enters = 0
    headroom_sum = 0.0
    headroom_n = 0

    for tick in ticks:
        outcome = evaluate_entry(
            DecisionInputs(
                strike=tick.strike,
                p_now=tick.p_now,
                m=tick.m,
                sigma_used=tick.sigma_used,
                sigma_floor=params.sigma_floor,
                k=params.k_vol_buffer,
                delta_oracle=params.delta_oracle,
                slope_b=tick.slope_b,
                drawdown_from_high_5m=tick.drawdown_from_high_5m,
                bounce_from_low_5m=tick.bounce_from_low_5m,
                dd_th=params.drawdown_threshold,
                bb_th=params.bounce_threshold,
                spread_up=tick.spread_up,
                spread_down=tick.spread_down,
                q_exec_up=tick.q_exec_up,
                q_exec_down=tick.q_exec_down,
                est_slippage_up=tick.est_slippage_up,
                est_slippage_down=tick.est_slippage_down,
                est_taker_fee=params.est_taker_fee,
                est_maker_friction=params.est_maker_friction,
                c_floor=params.c_floor,
                m0=params.m0,
            )
        )
        outcomes.append(outcome)
        decision_counts[outcome.action] += 1

        if outcome.action == "SAFE_MODE":
            safe_modes += 1

        if outcome.reason == "INSIDE_BUFFER" or outcome.reason == "Q_EXEC_ABOVE_LIMIT_MAX":
            blockers[outcome.reason] += 1
        elif outcome.action in {"ABORT", "NO_TRADE_ZONE"}:
            blockers[outcome.reason] += 1

        if outcome.reason.startswith("UNIT_ERROR:"):
            unit_errors += 1

        if outcome.action.startswith("ENTER_"):
            enters += 1
            if math.isfinite(outcome.q_exec):
                finite_q_exec_enters += 1
            if outcome.costs is not None and math.isfinite(outcome.q_exec):
                headroom = outcome.costs.limit_max - outcome.q_exec
                headroom_sum += headroom
                headroom_n += 1
                if _is_filled_proxy(headroom=headroom, spread=outcome.costs.spread):
                    fills += 1

    ticks_n = len(ticks)
    enter_rate = (enters / ticks_n) if ticks_n else 0.0
    avg_headroom = (headroom_sum / headroom_n) if headroom_n else 0.0
    blocker_ratio = (
        (blockers.get("INSIDE_BUFFER", 0) + blockers.get("Q_EXEC_ABOVE_LIMIT_MAX", 0)) / ticks_n
        if ticks_n
        else 0.0
    )
    q_exec_finite_rate = (finite_q_exec_enters / enters) if enters else 1.0

    metrics = ReplayMetrics(
        ticks=ticks_n,
        enter_count=enters,
        fill_count=fills,
        cancel_count=cancels,
        replace_count=replaces,
        safe_mode_count=safe_modes,
        unit_error_count=unit_errors,
        enter_rate=enter_rate,
        avg_limit_headroom=avg_headroom,
        blocker_ratio=blocker_ratio,
        q_exec_finite_rate=q_exec_finite_rate,
        decision_counts=dict(decision_counts),
        blocker_reason_counts=dict(blockers),
        double_open_incident=0,
        atomic_replace_violation=0,
    )
    return metrics, outcomes


def observed_metrics_from_ticks(ticks: list[ReplayTick]) -> ReplayMetrics:
    decision_counts: Counter[str] = Counter()
    blockers: Counter[str] = Counter()

    enters = 0
    fills = 0
    cancels = 0
    replaces = 0
    safe_modes = 0
    unit_errors = 0

    for tick in ticks:
        decision = tick.logged_decision or "UNKNOWN"
        reason = tick.logged_reason or "UNKNOWN"
        decision_counts[decision] += 1

        if decision.startswith("ENTER_"):
            enters += 1
        if decision == "SAFE_MODE":
            safe_modes += 1

        if reason:
            if reason.startswith("UNIT_ERROR:"):
                unit_errors += 1
            if decision in {"ABORT", "NO_TRADE_ZONE", "SAFE_MODE"}:
                blockers[reason] += 1

        c_fill, c_cancel, c_replace = _action_counts(tick.logged_execution_actions)
        fills += c_fill
        cancels += c_cancel
        replaces += c_replace

    ticks_n = len(ticks)
    enter_rate = (enters / ticks_n) if ticks_n else 0.0
    blocker_ratio = (
        (blockers.get("INSIDE_BUFFER", 0) + blockers.get("Q_EXEC_ABOVE_LIMIT_MAX", 0)) / ticks_n
        if ticks_n
        else 0.0
    )

    return ReplayMetrics(
        ticks=ticks_n,
        enter_count=enters,
        fill_count=fills,
        cancel_count=cancels,
        replace_count=replaces,
        safe_mode_count=safe_modes,
        unit_error_count=unit_errors,
        enter_rate=enter_rate,
        avg_limit_headroom=0.0,
        blocker_ratio=blocker_ratio,
        q_exec_finite_rate=1.0,
        decision_counts=dict(decision_counts),
        blocker_reason_counts=dict(blockers),
        double_open_incident=0,
        atomic_replace_violation=0,
    )


def parity_summary(ticks: list[ReplayTick], params: ParamSet) -> dict[str, Any]:
    observed = observed_metrics_from_ticks(ticks)
    replay_metrics, outcomes = replay_with_params(ticks, params)

    comparable = 0
    action_match = 0
    reason_match = 0
    for tick, outcome in zip(ticks, outcomes):
        if tick.logged_decision is None:
            continue
        comparable += 1
        if tick.logged_decision == outcome.action:
            action_match += 1
        if tick.logged_reason is not None and tick.logged_reason == outcome.reason:
            reason_match += 1

    return {
        "observed": asdict(observed),
        "replay": asdict(replay_metrics),
        "parity_diff": {
            "comparable_ticks": comparable,
            "action_match_rate": (action_match / comparable) if comparable else 0.0,
            "reason_match_rate": (reason_match / comparable) if comparable else 0.0,
            "enter_rate_abs_diff": abs(observed.enter_rate - replay_metrics.enter_rate),
            "unit_error_abs_diff": abs(observed.unit_error_count - replay_metrics.unit_error_count),
        },
    }


def _is_filled_proxy(*, headroom: float, spread: float) -> bool:
    if not math.isfinite(headroom) or not math.isfinite(spread):
        return False
    if spread < 0.0:
        return False
    # Deterministic proxy fill model for offline search.
    return headroom > max(0.0015, 0.25 * spread)


def _action_counts(actions: list[dict]) -> tuple[int, int, int]:
    fills = 0
    cancels = 0
    replaces = 0
    for action in actions:
        a = str(action.get("action") or "").lower()
        if a == "fill":
            fills += 1
        elif a == "cancel":
            cancels += 1
        elif a == "replace":
            replaces += 1
    return fills, cancels, replaces


def _to_int(value: Any) -> int | None:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _to_finite_float(value: Any) -> float | None:
    try:
        out = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(out):
        return None
    return out


def _to_float_allow_inf(value: Any, default: float) -> float:
    if value is None:
        return default
    try:
        out = float(value)
    except (TypeError, ValueError):
        return default
    return out


def _to_text(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value)
    return text if text else None
