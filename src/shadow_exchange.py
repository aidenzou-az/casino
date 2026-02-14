from __future__ import annotations

import math
import random
import time
from dataclasses import dataclass
from typing import Any, Literal

from .orderbook import OrderBookSnapshot, q_exec


@dataclass(frozen=True)
class ShadowConfig:
    latency_logn_mu_ms: float = 120.0
    latency_logn_sigma: float = 0.6
    tick_epsilon_mult: float = 1.0
    p_fill_when_touch: float = 0.0
    match_snapshot_policy: str = "nearest_or_next"


@dataclass
class ShadowOrder:
    order_id: str
    token_id: str
    price: float
    size: float
    post_only: bool
    tif: str
    status: str
    created_ts: float
    decision_ts: float
    sim_latency_ms: float
    arrival_ts: float
    q_ref: float
    direction: str
    epoch_end: int | None
    side: Literal["buy", "sell"] = "buy"


@dataclass(frozen=True)
class ShadowEvent:
    order_id: str
    token_id: str
    direction: str
    shares: float
    limit_price: float
    post_only: bool
    tif: str
    decision_ts: float
    sim_latency_ms: float
    shadow_arrival_ts: float
    orderbook_ts_used_for_match: float | None
    q_ref: float
    q_exec_at_arrival: float | None
    q_fill: float | None
    fee_paid_usdc: float
    slippage_cost_usdc: float
    latency_drag_cost_usdc: float
    order_state: str
    fill_reason: str
    epoch_end: int | None

    def to_row(self) -> dict[str, Any]:
        return {
            "order_id": self.order_id,
            "token_id": self.token_id,
            "direction": self.direction,
            "shares": self.shares,
            "limit_price": self.limit_price,
            "post_only": self.post_only,
            "tif": self.tif,
            "decision_ts": self.decision_ts,
            "sim_latency_ms": self.sim_latency_ms,
            "shadow_arrival_ts": self.shadow_arrival_ts,
            "orderbook_ts_used_for_match": self.orderbook_ts_used_for_match,
            "q_ref": self.q_ref,
            "Q_exec_at_arrival": self.q_exec_at_arrival,
            "q_fill": self.q_fill,
            "fee_paid_usdc": self.fee_paid_usdc,
            "slippage_cost_usdc": self.slippage_cost_usdc,
            "latency_drag_cost_usdc": self.latency_drag_cost_usdc,
            "order_state": self.order_state,
            "fill_reason": self.fill_reason,
            "epoch_end": self.epoch_end,
        }


@dataclass(frozen=True)
class ShadowFill:
    order_id: str
    token_id: str
    price: float
    size: float
    filled_ts: float
    q_ref: float
    q_exec_at_arrival: float
    sim_latency_ms: float
    shadow_arrival_ts: float
    orderbook_ts_used_for_match: float
    fee_paid_usdc: float
    slippage_cost_usdc: float
    latency_drag_cost_usdc: float
    fill_reason: str


@dataclass(frozen=True)
class ShadowExpire:
    order_id: str
    token_id: str
    expired_ts: float


class ShadowExchange:
    def __init__(self, config: ShadowConfig, seed: int = 7) -> None:
        self.config = config
        self._rng = random.Random(seed)
        self._counter = 0
        self._orders: dict[str, ShadowOrder] = {}

    def place_order(
        self,
        token_id: str,
        price: float,
        size: float,
        *,
        post_only: bool = True,
        tif: str = "GTC",
        decision_ts: float | None = None,
        q_ref: float | None = None,
        direction: str = "UP",
        epoch_end: int | None = None,
    ) -> str:
        now = time.time() if decision_ts is None else float(decision_ts)
        self._counter += 1
        order_id = f"shadow-{self._counter}"

        sigma = max(1e-9, self.config.latency_logn_sigma)
        mu = math.log(max(1.0, self.config.latency_logn_mu_ms)) - 0.5 * sigma * sigma
        sim_latency_ms = max(0.0, self._rng.lognormvariate(mu, sigma))
        arrival_ts = now + (sim_latency_ms / 1000.0)

        q_ref_use = float(price if q_ref is None else q_ref)
        self._orders[order_id] = ShadowOrder(
            order_id=order_id,
            token_id=token_id,
            price=float(price),
            size=float(size),
            post_only=post_only,
            tif=str(tif),
            status="PENDING",
            created_ts=now,
            decision_ts=now,
            sim_latency_ms=sim_latency_ms,
            arrival_ts=arrival_ts,
            q_ref=q_ref_use,
            direction=direction,
            epoch_end=epoch_end,
        )
        return order_id

    def cancel_order(self, order_id: str) -> bool:
        order = self._orders.get(order_id)
        if order is None:
            return False
        if order.status in {"CANCELED", "FILLED", "EXPIRED"}:
            return True
        order.status = "CANCELED"
        return True

    def is_order_open(self, order_id: str) -> bool:
        order = self._orders.get(order_id)
        if order is None:
            return False
        return order.status in {"PENDING", "OPEN"}

    def get_order(self, order_id: str) -> ShadowOrder | None:
        return self._orders.get(order_id)

    def process_orderbook(
        self,
        *,
        token_id: str,
        snapshot: OrderBookSnapshot,
        now_ts: float,
        tick_size: float,
    ) -> tuple[list[ShadowFill], list[ShadowEvent]]:
        fills: list[ShadowFill] = []
        logs: list[ShadowEvent] = []

        for order in self._orders.values():
            if order.token_id != token_id:
                continue
            if order.status not in {"PENDING", "OPEN"}:
                continue
            if now_ts < order.arrival_ts:
                continue

            qx = q_exec(snapshot, size=order.size, side=order.side)
            if not math.isfinite(qx):
                if order.status == "PENDING":
                    order.status = "OPEN"
                    logs.append(
                        self._mk_event(
                            order,
                            orderbook_ts=now_ts,
                            q_exec_at_arrival=None,
                            q_fill=None,
                            order_state="OPEN",
                            fill_reason="NO_DEPTH",
                        )
                    )
                continue

            tick_epsilon = max(0.0, self.config.tick_epsilon_mult * max(1e-9, tick_size))
            fills_now = False
            fill_reason = "NO_FILL"

            if order.post_only:
                if order.side == "buy":
                    if qx < (order.price - tick_epsilon):
                        fills_now = True
                        fill_reason = "STRICT_CROSS"
                    elif abs(qx - order.price) <= tick_epsilon and self.config.p_fill_when_touch > 0:
                        if self._rng.random() < self.config.p_fill_when_touch:
                            fills_now = True
                            fill_reason = "TOUCH_PROB"
                else:
                    if qx > (order.price + tick_epsilon):
                        fills_now = True
                        fill_reason = "STRICT_CROSS"
                    elif abs(qx - order.price) <= tick_epsilon and self.config.p_fill_when_touch > 0:
                        if self._rng.random() < self.config.p_fill_when_touch:
                            fills_now = True
                            fill_reason = "TOUCH_PROB"
            else:
                fills_now = True
                fill_reason = "TAKER_Q_EXEC"

            if fills_now:
                order.status = "FILLED"
                q_fill = float(qx)
                if order.side == "buy":
                    slippage_cost = order.size * max(0.0, q_fill - order.q_ref)
                else:
                    slippage_cost = order.size * max(0.0, order.q_ref - q_fill)
                fill = ShadowFill(
                    order_id=order.order_id,
                    token_id=order.token_id,
                    price=q_fill,
                    size=order.size,
                    filled_ts=now_ts,
                    q_ref=order.q_ref,
                    q_exec_at_arrival=qx,
                    sim_latency_ms=order.sim_latency_ms,
                    shadow_arrival_ts=order.arrival_ts,
                    orderbook_ts_used_for_match=now_ts,
                    fee_paid_usdc=0.0,
                    slippage_cost_usdc=slippage_cost,
                    latency_drag_cost_usdc=0.0,
                    fill_reason=fill_reason,
                )
                fills.append(fill)
                logs.append(
                    self._mk_event(
                        order,
                        orderbook_ts=now_ts,
                        q_exec_at_arrival=qx,
                        q_fill=q_fill,
                        order_state="FILLED",
                        fill_reason=fill_reason,
                        slippage_cost_usdc=slippage_cost,
                    )
                )
            elif order.status == "PENDING":
                order.status = "OPEN"
                logs.append(
                    self._mk_event(
                        order,
                        orderbook_ts=now_ts,
                        q_exec_at_arrival=qx,
                        q_fill=None,
                        order_state="OPEN",
                        fill_reason="NO_FILL",
                    )
                )

        return fills, logs

    def expire_open_orders(self, *, epoch_end: int, now_ts: float) -> tuple[list[ShadowExpire], list[ShadowEvent]]:
        expired: list[ShadowExpire] = []
        logs: list[ShadowEvent] = []
        for order in self._orders.values():
            if order.status not in {"PENDING", "OPEN"}:
                continue
            if order.epoch_end is not None and order.epoch_end != epoch_end:
                continue
            order.status = "EXPIRED"
            expired.append(ShadowExpire(order_id=order.order_id, token_id=order.token_id, expired_ts=now_ts))
            logs.append(
                self._mk_event(
                    order,
                    orderbook_ts=now_ts,
                    q_exec_at_arrival=None,
                    q_fill=None,
                    order_state="EXPIRED",
                    fill_reason="EPOCH_END",
                )
            )
        return expired, logs

    def _mk_event(
        self,
        order: ShadowOrder,
        *,
        orderbook_ts: float | None,
        q_exec_at_arrival: float | None,
        q_fill: float | None,
        order_state: str,
        fill_reason: str,
        fee_paid_usdc: float = 0.0,
        slippage_cost_usdc: float = 0.0,
        latency_drag_cost_usdc: float = 0.0,
    ) -> ShadowEvent:
        return ShadowEvent(
            order_id=order.order_id,
            token_id=order.token_id,
            direction=order.direction,
            shares=order.size,
            limit_price=order.price,
            post_only=order.post_only,
            tif=order.tif,
            decision_ts=order.decision_ts,
            sim_latency_ms=order.sim_latency_ms,
            shadow_arrival_ts=order.arrival_ts,
            orderbook_ts_used_for_match=orderbook_ts,
            q_ref=order.q_ref,
            q_exec_at_arrival=q_exec_at_arrival,
            q_fill=q_fill,
            fee_paid_usdc=fee_paid_usdc,
            slippage_cost_usdc=slippage_cost_usdc,
            latency_drag_cost_usdc=latency_drag_cost_usdc,
            order_state=order_state,
            fill_reason=fill_reason,
            epoch_end=order.epoch_end,
        )
