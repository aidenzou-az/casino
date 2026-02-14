from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Literal

from .costs import CostBreakdown, compute_costs
from .orderbook import OrderBookSnapshot, q_exec

SizingMode = Literal["hybrid", "pure_kelly", "buckets_only"]
NonConvergePolicy = Literal["abort_tick", "epoch_safe_mode", "global_safe_mode"]
SlippageGateMode = Literal["from_qexec", "in_cost"]


@dataclass(frozen=True)
class SizingInputs:
    p_win: float
    direction: Literal["UP", "DOWN"]
    token_id: str
    orderbook_direction: OrderBookSnapshot
    spread_direction: float

    c_floor: float
    m0: float
    est_taker_fee: float
    est_maker_friction: float

    capital_allocated_usdc: float
    risk_min_usdc: float
    risk_max_usdc: float
    max_loss_per_trade_usdc: float

    lambda_kelly: float
    edge_min: float
    edge_mid: float
    edge_high: float
    sizing_mode: SizingMode

    qexec_iter_max: int
    qexec_iter_tol: float
    qexec_retry_scale: float
    qexec_retry_max: int
    nonconverge_policy: NonConvergePolicy

    tick_size: float
    min_size: float
    slippage_gate_mode: SlippageGateMode = "from_qexec"


@dataclass(frozen=True)
class SizingResult:
    ok: bool
    reason: str

    risk_usdc: float | None
    notional_usdc_target: float | None
    shares_final: float | None

    q0: float | None
    q_exec_final: float | None
    q_eff_final: float | None

    iterations_used: int
    retry_used: int

    edge_pre: float | None
    edge_bucket: str | None
    f_kelly_star: float | None
    f_kelly_used: float | None
    risk_kelly_raw: float | None
    risk_adjust_reason: str | None

    costs: CostBreakdown | None


@dataclass(frozen=True)
class _IterationResult:
    ok: bool
    reason: str
    shares_final: float | None
    q_exec_final: float | None
    iterations_used: int


class PositionSizer:
    def size_position(self, inputs: SizingInputs) -> SizingResult:
        q0 = _best_ask(inputs.orderbook_direction)
        if q0 is None:
            return self._fail("NO_DEPTH_FOR_SIZE", q0=None)

        try:
            probe_costs = compute_costs(
                spread=inputs.spread_direction,
                est_taker_fee=inputs.est_taker_fee,
                est_maker_friction=inputs.est_maker_friction,
                est_slippage=0.0,
                c_floor=inputs.c_floor,
                m0=inputs.m0,
                p_win=inputs.p_win,
                slippage_in_cost=(inputs.slippage_gate_mode == "in_cost"),
            )
        except ValueError as exc:
            return self._fail(f"UNIT_ERROR:{exc}", q0=q0)

        edge_pre = inputs.p_win - q0 - probe_costs.c_final - inputs.m0
        if edge_pre < inputs.edge_min:
            return self._fail(
                "NO_TRADE_EDGE_TOO_SMALL",
                q0=q0,
                edge_pre=edge_pre,
                edge_bucket="below_min",
                costs=probe_costs,
            )

        f_kelly_star = max(0.0, edge_pre / max(1e-12, 1.0 - q0))
        f_kelly_used = max(0.0, inputs.lambda_kelly * f_kelly_star)
        risk_kelly_raw = f_kelly_used * max(0.0, inputs.capital_allocated_usdc)

        edge_bucket = _edge_bucket(edge_pre, inputs.edge_mid, inputs.edge_high)
        risk_lower, risk_upper_bucket = _bucket_bounds(edge_bucket, inputs.risk_min_usdc, inputs.risk_max_usdc)

        if inputs.sizing_mode == "pure_kelly":
            risk_base = risk_kelly_raw
            risk_adjust_reason = "pure_kelly"
        elif inputs.sizing_mode == "buckets_only":
            risk_base = _bucket_target(edge_bucket, inputs.risk_min_usdc, inputs.risk_max_usdc)
            risk_adjust_reason = "edge_bucket"
        else:
            risk_base = _clamp(risk_kelly_raw, risk_lower, risk_upper_bucket)
            risk_adjust_reason = "hybrid_bucket_clamp"

        risk_upper = min(inputs.risk_max_usdc, inputs.max_loss_per_trade_usdc)
        if risk_upper < inputs.risk_min_usdc:
            return self._fail(
                "NO_TRADE_RISK_CAP_BELOW_MIN",
                q0=q0,
                edge_pre=edge_pre,
                edge_bucket=edge_bucket,
                f_kelly_star=f_kelly_star,
                f_kelly_used=f_kelly_used,
                risk_kelly_raw=risk_kelly_raw,
                risk_adjust_reason=risk_adjust_reason,
                costs=probe_costs,
            )

        risk_target = _clamp(risk_base, inputs.risk_min_usdc, risk_upper)
        if risk_target < inputs.risk_min_usdc:
            return self._fail(
                "NO_TRADE_BELOW_MIN_RISK",
                q0=q0,
                edge_pre=edge_pre,
                edge_bucket=edge_bucket,
                f_kelly_star=f_kelly_star,
                f_kelly_used=f_kelly_used,
                risk_kelly_raw=risk_kelly_raw,
                risk_adjust_reason=risk_adjust_reason,
                costs=probe_costs,
            )

        risk_attempt = risk_target
        for retry_used in range(max(0, inputs.qexec_retry_max) + 1):
            iter_result = self._iterate_to_fixed_point(
                orderbook=inputs.orderbook_direction,
                notional_target_usdc=risk_attempt,
                q0=q0,
                min_size=inputs.min_size,
                qexec_iter_max=max(1, inputs.qexec_iter_max),
                qexec_iter_tol=max(1e-9, inputs.qexec_iter_tol),
            )

            if not iter_result.ok:
                return self._fail(
                    iter_result.reason,
                    q0=q0,
                    risk_usdc=risk_attempt,
                    notional_usdc_target=risk_attempt,
                    iterations_used=iter_result.iterations_used,
                    retry_used=retry_used,
                    edge_pre=edge_pre,
                    edge_bucket=edge_bucket,
                    f_kelly_star=f_kelly_star,
                    f_kelly_used=f_kelly_used,
                    risk_kelly_raw=risk_kelly_raw,
                    risk_adjust_reason=risk_adjust_reason,
                    costs=probe_costs,
                )

            assert iter_result.shares_final is not None and iter_result.q_exec_final is not None
            slippage = max(0.0, iter_result.q_exec_final - q0)
            try:
                costs = compute_costs(
                    spread=inputs.spread_direction,
                    est_taker_fee=inputs.est_taker_fee,
                    est_maker_friction=inputs.est_maker_friction,
                    est_slippage=slippage,
                    c_floor=inputs.c_floor,
                    m0=inputs.m0,
                    p_win=inputs.p_win,
                    slippage_in_cost=(inputs.slippage_gate_mode == "in_cost"),
                )
            except ValueError as exc:
                return self._fail(
                    f"UNIT_ERROR:{exc}",
                    q0=q0,
                    risk_usdc=risk_attempt,
                    notional_usdc_target=risk_attempt,
                    shares_final=iter_result.shares_final,
                    q_exec_final=iter_result.q_exec_final,
                    q_eff_final=(iter_result.q_exec_final + probe_costs.c_final),
                    iterations_used=iter_result.iterations_used,
                    retry_used=retry_used,
                    edge_pre=edge_pre,
                    edge_bucket=edge_bucket,
                    f_kelly_star=f_kelly_star,
                    f_kelly_used=f_kelly_used,
                    risk_kelly_raw=risk_kelly_raw,
                    risk_adjust_reason=risk_adjust_reason,
                    costs=None,
                )

            if iter_result.q_exec_final <= costs.limit_max:
                return SizingResult(
                    ok=True,
                    reason="PASS",
                    risk_usdc=risk_attempt,
                    notional_usdc_target=risk_attempt,
                    shares_final=iter_result.shares_final,
                    q0=q0,
                    q_exec_final=iter_result.q_exec_final,
                    q_eff_final=(iter_result.q_exec_final + costs.c_final),
                    iterations_used=iter_result.iterations_used,
                    retry_used=retry_used,
                    edge_pre=edge_pre,
                    edge_bucket=edge_bucket,
                    f_kelly_star=f_kelly_star,
                    f_kelly_used=f_kelly_used,
                    risk_kelly_raw=risk_kelly_raw,
                    risk_adjust_reason=risk_adjust_reason,
                    costs=costs,
                )

            if retry_used >= max(0, inputs.qexec_retry_max):
                return self._fail(
                    "ABORT_Q_EXEC_ABOVE_LIMIT_MAX_AFTER_RETRY",
                    q0=q0,
                    risk_usdc=risk_attempt,
                    notional_usdc_target=risk_attempt,
                    shares_final=iter_result.shares_final,
                    q_exec_final=iter_result.q_exec_final,
                    q_eff_final=(iter_result.q_exec_final + costs.c_final),
                    iterations_used=iter_result.iterations_used,
                    retry_used=retry_used,
                    edge_pre=edge_pre,
                    edge_bucket=edge_bucket,
                    f_kelly_star=f_kelly_star,
                    f_kelly_used=f_kelly_used,
                    risk_kelly_raw=risk_kelly_raw,
                    risk_adjust_reason=risk_adjust_reason,
                    costs=costs,
                )

            risk_attempt *= max(0.0, min(1.0, inputs.qexec_retry_scale))

        return self._fail(
            "ABORT_Q_EXEC_ABOVE_LIMIT_MAX_AFTER_RETRY",
            q0=q0,
            edge_pre=edge_pre,
            edge_bucket=edge_bucket,
            f_kelly_star=f_kelly_star,
            f_kelly_used=f_kelly_used,
            risk_kelly_raw=risk_kelly_raw,
            risk_adjust_reason=risk_adjust_reason,
            costs=probe_costs,
        )

    def _iterate_to_fixed_point(
        self,
        *,
        orderbook: OrderBookSnapshot,
        notional_target_usdc: float,
        q0: float,
        min_size: float,
        qexec_iter_max: int,
        qexec_iter_tol: float,
    ) -> _IterationResult:
        q_est = q0
        shares_next = 0.0
        iterations = 0

        for i in range(1, qexec_iter_max + 1):
            iterations = i
            if (not math.isfinite(q_est)) or q_est <= 0:
                return _IterationResult(False, "INVALID_Q_EST", None, None, iterations)

            shares_i = notional_target_usdc / q_est
            if (not math.isfinite(shares_i)) or shares_i <= 0:
                return _IterationResult(False, "INVALID_SHARE_SIZE", None, None, iterations)

            q_exec_i = q_exec(orderbook, size=shares_i, side="buy")
            if (not math.isfinite(q_exec_i)) or q_exec_i <= 0:
                return _IterationResult(False, "NO_DEPTH_FOR_SIZE", None, None, iterations)

            shares_next = notional_target_usdc / q_exec_i
            rel = abs(shares_next - shares_i) / max(shares_i, 1e-12)
            if rel < qexec_iter_tol:
                break
            q_est = q_exec_i
        else:
            return _IterationResult(False, "NONCONVERGED", None, None, iterations)

        shares_final = _quantize_down(shares_next, min_size)
        if shares_final <= 0:
            return _IterationResult(False, "NO_TRADE_BELOW_MIN_SIZE", None, None, iterations)

        q_exec_final = q_exec(orderbook, size=shares_final, side="buy")
        if (not math.isfinite(q_exec_final)) or q_exec_final <= 0:
            return _IterationResult(False, "NO_DEPTH_FOR_SIZE", None, None, iterations)

        return _IterationResult(True, "PASS", shares_final, q_exec_final, iterations)

    def _fail(
        self,
        reason: str,
        *,
        q0: float | None,
        risk_usdc: float | None = None,
        notional_usdc_target: float | None = None,
        shares_final: float | None = None,
        q_exec_final: float | None = None,
        q_eff_final: float | None = None,
        iterations_used: int = 0,
        retry_used: int = 0,
        edge_pre: float | None = None,
        edge_bucket: str | None = None,
        f_kelly_star: float | None = None,
        f_kelly_used: float | None = None,
        risk_kelly_raw: float | None = None,
        risk_adjust_reason: str | None = None,
        costs: CostBreakdown | None = None,
    ) -> SizingResult:
        return SizingResult(
            ok=False,
            reason=reason,
            risk_usdc=risk_usdc,
            notional_usdc_target=notional_usdc_target,
            shares_final=shares_final,
            q0=q0,
            q_exec_final=q_exec_final,
            q_eff_final=q_eff_final,
            iterations_used=iterations_used,
            retry_used=retry_used,
            edge_pre=edge_pre,
            edge_bucket=edge_bucket,
            f_kelly_star=f_kelly_star,
            f_kelly_used=f_kelly_used,
            risk_kelly_raw=risk_kelly_raw,
            risk_adjust_reason=risk_adjust_reason,
            costs=costs,
        )


def _best_ask(orderbook: OrderBookSnapshot) -> float | None:
    if not orderbook.asks:
        return None
    out = min(level.price for level in orderbook.asks)
    if (not math.isfinite(out)) or out <= 0:
        return None
    return out


def _edge_bucket(edge_pre: float, edge_mid: float, edge_high: float) -> str:
    if edge_pre < edge_mid:
        return "low"
    if edge_pre < edge_high:
        return "mid"
    return "high"


def _bucket_bounds(edge_bucket: str, risk_min_usdc: float, risk_max_usdc: float) -> tuple[float, float]:
    mid = 0.5 * (risk_min_usdc + risk_max_usdc)
    if edge_bucket == "low":
        return risk_min_usdc, risk_min_usdc
    if edge_bucket == "mid":
        return risk_min_usdc, mid
    return mid, risk_max_usdc


def _bucket_target(edge_bucket: str, risk_min_usdc: float, risk_max_usdc: float) -> float:
    mid = 0.5 * (risk_min_usdc + risk_max_usdc)
    if edge_bucket == "low":
        return risk_min_usdc
    if edge_bucket == "mid":
        return mid
    return risk_max_usdc


def _quantize_down(value: float, step: float) -> float:
    if value <= 0:
        return 0.0
    if step <= 0:
        return value
    units = math.floor(value / step)
    if units <= 0:
        return 0.0
    return units * step


def _clamp(value: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, value))
