from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class CostBreakdown:
    spread: float
    est_taker_fee: float
    est_maker_friction: float
    est_slippage: float
    c_floor: float
    c_dynamic: float
    c_final: float
    m0: float
    p_win: float
    limit_max: float


def validate_probability_unit(name: str, value: float) -> None:
    if not (0.0 <= value <= 1.0):
        raise ValueError(f"{name} must be in [0,1], got {value}")


def compute_costs(
    *,
    spread: float,
    est_taker_fee: float,
    est_maker_friction: float,
    est_slippage: float,
    c_floor: float,
    m0: float,
    p_win: float,
    slippage_in_cost: bool = False,
) -> CostBreakdown:
    for key, value in {
        "spread": spread,
        "est_taker_fee": est_taker_fee,
        "est_maker_friction": est_maker_friction,
        "est_slippage": est_slippage,
        "c_floor": c_floor,
        "m0": m0,
        "p_win": p_win,
    }.items():
        validate_probability_unit(key, value)

    c_dynamic = spread + max(est_taker_fee, est_maker_friction)
    if slippage_in_cost:
        c_dynamic += est_slippage
    c_final = max(c_floor, c_dynamic)
    limit_max = p_win - (c_final + m0)

    return CostBreakdown(
        spread=spread,
        est_taker_fee=est_taker_fee,
        est_maker_friction=est_maker_friction,
        est_slippage=est_slippage,
        c_floor=c_floor,
        c_dynamic=c_dynamic,
        c_final=c_final,
        m0=m0,
        p_win=p_win,
        limit_max=limit_max,
    )
