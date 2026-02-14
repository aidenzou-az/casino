from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Any, Protocol

from .config import BotConfig
from .execution import OrderGateway
from .orderbook import OrderBookSnapshot
from .paper_gateway import PaperGateway
from .shadow_exchange import ShadowConfig, ShadowExchange


class Phase2Engine(OrderGateway, Protocol):
    def set_tick_context(
        self,
        *,
        now_ts: float,
        epoch_end: int,
        token_to_snapshot: dict[str, OrderBookSnapshot],
        token_to_direction: dict[str, str],
    ) -> None:
        ...

    def maybe_fill_for_token(
        self,
        *,
        token_id: str,
        snapshot: OrderBookSnapshot,
        tick_size: float,
        now_ts: float,
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        ...

    def on_epoch_end(self, *, epoch_end: int, now_ts: float) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        ...

    def get_order(self, order_id: str) -> Any | None:
        ...


@dataclass
class _DecisionCtx:
    now_ts: float = 0.0
    epoch_end: int = 0
    token_to_snapshot: dict[str, OrderBookSnapshot] | None = None
    token_to_direction: dict[str, str] | None = None


class LegacyPhase2Engine:
    def __init__(self, seed: int = 7) -> None:
        self._gateway = PaperGateway(seed=seed)

    def set_tick_context(
        self,
        *,
        now_ts: float,
        epoch_end: int,
        token_to_snapshot: dict[str, OrderBookSnapshot],
        token_to_direction: dict[str, str],
    ) -> None:
        return

    def place_order(self, token_id: str, price: float, size: float, post_only: bool = True) -> str:
        return self._gateway.place_order(token_id=token_id, price=price, size=size, post_only=post_only)

    def cancel_order(self, order_id: str) -> bool:
        return self._gateway.cancel_order(order_id)

    def is_order_open(self, order_id: str) -> bool:
        return self._gateway.is_order_open(order_id)

    def get_order(self, order_id: str) -> Any | None:
        return self._gateway.get_order(order_id)

    def maybe_fill_for_token(
        self,
        *,
        token_id: str,
        snapshot: OrderBookSnapshot,
        tick_size: float,
        now_ts: float,
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        best_bid = snapshot.bids[0].price if snapshot.bids else 0.0
        best_ask = snapshot.asks[0].price if snapshot.asks else 1.0
        fills = self._gateway.maybe_fill_buy_orders(
            token_id=token_id,
            best_bid=best_bid,
            best_ask=best_ask,
            tick_size=tick_size,
            now_ts=now_ts,
        )
        actions = [
            {
                "action": "fill",
                "order_id": fill.order_id,
                "price": fill.price,
                "size": fill.size,
                "status": "FILLED",
            }
            for fill in fills
        ]
        return actions, []

    def on_epoch_end(self, *, epoch_end: int, now_ts: float) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        return [], []


class ShadowPhase2Engine:
    def __init__(self, config: BotConfig) -> None:
        self._exchange = ShadowExchange(
            ShadowConfig(
                latency_logn_mu_ms=config.shadow_latency_logn_mu_ms,
                latency_logn_sigma=config.shadow_latency_logn_sigma,
                tick_epsilon_mult=config.shadow_tick_epsilon_mult,
                p_fill_when_touch=max(0.0, min(1.0, config.shadow_p_fill_when_touch)),
                match_snapshot_policy=config.shadow_match_snapshot_policy,
            ),
            seed=config.paper_seed,
        )
        self._ctx = _DecisionCtx()

    def set_tick_context(
        self,
        *,
        now_ts: float,
        epoch_end: int,
        token_to_snapshot: dict[str, OrderBookSnapshot],
        token_to_direction: dict[str, str],
    ) -> None:
        self._ctx = _DecisionCtx(
            now_ts=now_ts,
            epoch_end=epoch_end,
            token_to_snapshot=token_to_snapshot,
            token_to_direction=token_to_direction,
        )

    def place_order(self, token_id: str, price: float, size: float, post_only: bool = True) -> str:
        q_ref = float(price)
        direction = "UP"
        if self._ctx.token_to_direction is not None:
            direction = str(self._ctx.token_to_direction.get(token_id, "UP"))
        if self._ctx.token_to_snapshot is not None:
            snapshot = self._ctx.token_to_snapshot.get(token_id)
            if snapshot is not None and snapshot.asks:
                q_ref = min(level.price for level in snapshot.asks)

        order_id = self._exchange.place_order(
            token_id=token_id,
            price=price,
            size=size,
            post_only=post_only,
            decision_ts=self._ctx.now_ts or time.time(),
            q_ref=q_ref,
            direction=direction,
            epoch_end=self._ctx.epoch_end if self._ctx.epoch_end > 0 else None,
        )
        return order_id

    def cancel_order(self, order_id: str) -> bool:
        return self._exchange.cancel_order(order_id)

    def is_order_open(self, order_id: str) -> bool:
        return self._exchange.is_order_open(order_id)

    def get_order(self, order_id: str) -> Any | None:
        return self._exchange.get_order(order_id)

    def maybe_fill_for_token(
        self,
        *,
        token_id: str,
        snapshot: OrderBookSnapshot,
        tick_size: float,
        now_ts: float,
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        fills, logs = self._exchange.process_orderbook(
            token_id=token_id,
            snapshot=snapshot,
            now_ts=now_ts,
            tick_size=tick_size,
        )
        actions = [
            {
                "action": "fill",
                "order_id": fill.order_id,
                "price": fill.price,
                "size": fill.size,
                "status": "FILLED",
                "q_ref": fill.q_ref,
                "q_fill": fill.price,
                "Q_exec_at_arrival": fill.q_exec_at_arrival,
                "sim_latency_ms": fill.sim_latency_ms,
                "shadow_arrival_ts": fill.shadow_arrival_ts,
                "orderbook_ts_used_for_match": fill.orderbook_ts_used_for_match,
                "fee_paid_usdc": fill.fee_paid_usdc,
                "slippage_cost_usdc": fill.slippage_cost_usdc,
                "latency_drag_cost_usdc": fill.latency_drag_cost_usdc,
                "fill_reason": fill.fill_reason,
                "maker": True,
            }
            for fill in fills
        ]
        return actions, [item.to_row() for item in logs]

    def on_epoch_end(self, *, epoch_end: int, now_ts: float) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        expired, logs = self._exchange.expire_open_orders(epoch_end=epoch_end, now_ts=now_ts)
        actions = [
            {
                "action": "expired",
                "order_id": item.order_id,
                "token_id": item.token_id,
                "status": "EXPIRED",
            }
            for item in expired
        ]
        return actions, [item.to_row() for item in logs]


def build_phase2_engine(config: BotConfig) -> Phase2Engine:
    if (config.phase2_engine == "shadow_v23") != bool(config.shadow_mode_enabled):
        raise ValueError(
            "phase2 engine config mismatch: BOT_PHASE2_ENGINE and BOT_SHADOW_MODE_ENABLED must agree"
        )
    if config.phase2_engine == "shadow_v23":
        return ShadowPhase2Engine(config)
    return LegacyPhase2Engine(seed=config.paper_seed)
