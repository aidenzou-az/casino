from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from .costs import CostBreakdown
from .orderbook import OrderBookSnapshot


@dataclass
class ActiveEntryContext:
    direction: str
    token_id: str
    limit_max: float
    size: float


def best_post_only_price(snapshot: OrderBookSnapshot, tick_size: float, limit_max: float) -> float:
    if snapshot.bids:
        bid = snapshot.bids[0].price
    else:
        bid = 0.5
    return min(limit_max, bid + max(0.0, tick_size))


def costs_dict(costs: CostBreakdown | None) -> dict[str, Any]:
    if costs is None:
        return {
            "Spread": None,
            "Est_Taker_Fee": None,
            "Est_Maker_Friction": None,
            "Est_Slippage": None,
            "c_floor": None,
            "c_dynamic": None,
            "c_final": None,
            "m0": None,
            "Limit_max": None,
        }

    return {
        "Spread": costs.spread,
        "Est_Taker_Fee": costs.est_taker_fee,
        "Est_Maker_Friction": costs.est_maker_friction,
        "Est_Slippage": costs.est_slippage,
        "c_floor": costs.c_floor,
        "c_dynamic": costs.c_dynamic,
        "c_final": costs.c_final,
        "m0": costs.m0,
        "Limit_max": costs.limit_max,
    }
