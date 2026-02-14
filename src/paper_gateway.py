from __future__ import annotations

import random
import time
from dataclasses import dataclass

from .execution import OrderGateway


@dataclass
class PaperOrder:
    order_id: str
    token_id: str
    price: float
    size: float
    created_ts: float
    post_only: bool
    status: str = "OPEN"
    filled_ts: float | None = None
    canceled_ts: float | None = None


@dataclass(frozen=True)
class PaperFillEvent:
    order_id: str
    token_id: str
    price: float
    size: float
    filled_ts: float


class PaperGateway(OrderGateway):
    def __init__(self, seed: int = 7) -> None:
        self._rng = random.Random(seed)
        self._orders: dict[str, PaperOrder] = {}
        self._counter = 0

    def place_order(self, token_id: str, price: float, size: float, post_only: bool = True) -> str:
        self._counter += 1
        order_id = f"paper-{self._counter}"
        self._orders[order_id] = PaperOrder(
            order_id=order_id,
            token_id=token_id,
            price=float(price),
            size=float(size),
            created_ts=time.time(),
            post_only=post_only,
        )
        return order_id

    def cancel_order(self, order_id: str) -> bool:
        order = self._orders.get(order_id)
        if order is None:
            return False
        if order.status == "OPEN":
            order.status = "CANCELED"
            order.canceled_ts = time.time()
        return True

    def is_order_open(self, order_id: str) -> bool:
        order = self._orders.get(order_id)
        return bool(order and order.status == "OPEN")

    def order_status(self, order_id: str) -> str:
        order = self._orders.get(order_id)
        if order is None:
            return "UNKNOWN"
        return order.status

    def get_order(self, order_id: str) -> PaperOrder | None:
        return self._orders.get(order_id)

    def mark_filled(self, order_id: str, ts: float | None = None) -> PaperFillEvent | None:
        order = self._orders.get(order_id)
        if order is None or order.status != "OPEN":
            return None
        fill_ts = time.time() if ts is None else ts
        order.status = "FILLED"
        order.filled_ts = fill_ts
        return PaperFillEvent(
            order_id=order.order_id,
            token_id=order.token_id,
            price=order.price,
            size=order.size,
            filled_ts=fill_ts,
        )

    def maybe_fill_buy_orders(
        self,
        *,
        token_id: str,
        best_bid: float,
        best_ask: float,
        tick_size: float,
        now_ts: float,
    ) -> list[PaperFillEvent]:
        fills: list[PaperFillEvent] = []
        for order in self._orders.values():
            if order.token_id != token_id or order.status != "OPEN":
                continue

            if order.price >= best_ask:
                filled = self.mark_filled(order.order_id, ts=now_ts)
                if filled:
                    fills.append(filled)
                continue

            # Queue-like maker fill probability with age and proximity to ask.
            ticks_from_ask = max(0.0, (best_ask - order.price) / max(tick_size, 1e-6))
            age_s = max(0.0, now_ts - order.created_ts)
            base_p = max(0.01, 0.20 - 0.04 * ticks_from_ask)
            age_boost = min(0.35, age_s * 0.03)
            spread_boost = min(0.10, max(0.0, 0.02 - max(0.0, best_ask - best_bid)))
            p_fill = max(0.0, min(0.95, base_p + age_boost + spread_boost))

            if self._rng.random() < p_fill:
                filled = self.mark_filled(order.order_id, ts=now_ts)
                if filled:
                    fills.append(filled)

        return fills
