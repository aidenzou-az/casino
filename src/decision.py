from __future__ import annotations

import math
from dataclasses import dataclass

from .costs import CostBreakdown, compute_costs
from .model import DriftResult, buffer_volatility, compute_drift, effective_time_minutes, entry_buffer, win_probability


@dataclass(frozen=True)
class DecisionInputs:
    strike: float
    p_now: float
    m: float
    sigma_used: float
    sigma_floor: float
    k: float
    delta_oracle: float

    slope_b: float
    drawdown_from_high_5m: float
    bounce_from_low_5m: float
    dd_th: float
    bb_th: float

    spread_up: float
    spread_down: float
    q_exec_up: float
    q_exec_down: float
    est_slippage_up: float
    est_slippage_down: float
    est_taker_fee: float
    est_maker_friction: float

    c_floor: float
    m0: float
    slippage_in_cost: bool = False


@dataclass(frozen=True)
class SignalOutcome:
    action: str
    reason: str
    direction: str

    m_eff: float
    buffer_vol: float
    buffer: float
    drift: DriftResult
    p_win_up: float
    p_win_directional: float


@dataclass(frozen=True)
class DecisionOutcome:
    action: str
    reason: str
    direction: str

    m_eff: float
    buffer_vol: float
    buffer: float
    drift: DriftResult
    p_win_up: float
    p_win_directional: float

    q_exec: float
    costs: CostBreakdown | None


def evaluate_signal(inputs: DecisionInputs) -> SignalOutcome:
    m_eff = effective_time_minutes(inputs.m)

    if inputs.m < 0.5:
        return SignalOutcome(
            action="ABORT",
            reason="M_LT_0_5_ORDER_MGMT_ONLY",
            direction="NONE",
            m_eff=m_eff,
            buffer_vol=0.0,
            buffer=0.0,
            drift=DriftResult(mu=0.0, mu_cap=0.0),
            p_win_up=0.5,
            p_win_directional=0.5,
        )

    buffer_vol = buffer_volatility(
        p_now=inputs.p_now,
        sigma_used=max(inputs.sigma_used, inputs.sigma_floor),
        m_eff=m_eff,
        k=inputs.k,
    )
    buffer = entry_buffer(inputs.delta_oracle, buffer_vol)

    if abs(inputs.p_now - inputs.strike) < buffer:
        return SignalOutcome(
            action="NO_TRADE_ZONE",
            reason="INSIDE_BUFFER",
            direction="NONE",
            m_eff=m_eff,
            buffer_vol=buffer_vol,
            buffer=buffer,
            drift=DriftResult(mu=0.0, mu_cap=0.0),
            p_win_up=0.5,
            p_win_directional=0.5,
        )

    drift = compute_drift(
        slope_b=inputs.slope_b,
        p_now=inputs.p_now,
        sigma_used=max(inputs.sigma_used, inputs.sigma_floor),
        drawdown_from_high_5m=inputs.drawdown_from_high_5m,
        bounce_from_low_5m=inputs.bounce_from_low_5m,
        dd_th=inputs.dd_th,
        bb_th=inputs.bb_th,
    )

    p_win_up = win_probability(
        p_now=inputs.p_now,
        strike=inputs.strike,
        mu=drift.mu,
        m_eff=m_eff,
        sigma_used=max(inputs.sigma_used, inputs.sigma_floor),
    )

    direction = "UP" if p_win_up >= 0.5 else "DOWN"
    p_win_directional = p_win_up if direction == "UP" else (1.0 - p_win_up)
    return SignalOutcome(
        action="ENTER_UP" if direction == "UP" else "ENTER_DOWN",
        reason="PASS",
        direction=direction,
        m_eff=m_eff,
        buffer_vol=buffer_vol,
        buffer=buffer,
        drift=drift,
        p_win_up=p_win_up,
        p_win_directional=p_win_directional,
    )


def evaluate_entry(inputs: DecisionInputs) -> DecisionOutcome:
    signal = evaluate_signal(inputs)
    if not signal.action.startswith("ENTER_"):
        return DecisionOutcome(
            action=signal.action,
            reason=signal.reason,
            direction=signal.direction,
            m_eff=signal.m_eff,
            buffer_vol=signal.buffer_vol,
            buffer=signal.buffer,
            drift=signal.drift,
            p_win_up=signal.p_win_up,
            p_win_directional=signal.p_win_directional,
            q_exec=math.inf,
            costs=None,
        )

    direction = signal.direction
    p_win = signal.p_win_directional
    q_exec = inputs.q_exec_up if direction == "UP" else inputs.q_exec_down
    spread = inputs.spread_up if direction == "UP" else inputs.spread_down
    est_slippage = inputs.est_slippage_up if direction == "UP" else inputs.est_slippage_down

    try:
        costs = compute_costs(
            spread=spread,
            est_taker_fee=inputs.est_taker_fee,
            est_maker_friction=inputs.est_maker_friction,
            est_slippage=est_slippage,
            c_floor=inputs.c_floor,
            m0=inputs.m0,
            p_win=p_win,
            slippage_in_cost=inputs.slippage_in_cost,
        )
    except ValueError as exc:
        return DecisionOutcome(
            action="ABORT",
            reason=f"UNIT_ERROR:{exc}",
            direction=direction,
            m_eff=signal.m_eff,
            buffer_vol=signal.buffer_vol,
            buffer=signal.buffer,
            drift=signal.drift,
            p_win_up=signal.p_win_up,
            p_win_directional=p_win,
            q_exec=q_exec,
            costs=None,
        )

    if not math.isfinite(q_exec):
        return DecisionOutcome(
            action="ABORT",
            reason="NO_DEPTH_FOR_SIZE",
            direction=direction,
            m_eff=signal.m_eff,
            buffer_vol=signal.buffer_vol,
            buffer=signal.buffer,
            drift=signal.drift,
            p_win_up=signal.p_win_up,
            p_win_directional=p_win,
            q_exec=q_exec,
            costs=costs,
        )

    if q_exec > costs.limit_max:
        return DecisionOutcome(
            action="ABORT",
            reason="Q_EXEC_ABOVE_LIMIT_MAX",
            direction=direction,
            m_eff=signal.m_eff,
            buffer_vol=signal.buffer_vol,
            buffer=signal.buffer,
            drift=signal.drift,
            p_win_up=signal.p_win_up,
            p_win_directional=p_win,
            q_exec=q_exec,
            costs=costs,
        )

    return DecisionOutcome(
        action="ENTER_UP" if direction == "UP" else "ENTER_DOWN",
        reason="PASS",
        direction=direction,
        m_eff=signal.m_eff,
        buffer_vol=signal.buffer_vol,
        buffer=signal.buffer,
        drift=signal.drift,
        p_win_up=signal.p_win_up,
        p_win_directional=p_win,
        q_exec=q_exec,
        costs=costs,
    )
