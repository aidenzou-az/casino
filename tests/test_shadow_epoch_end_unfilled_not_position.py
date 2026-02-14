from __future__ import annotations

from src.orderbook import OrderBookSnapshot, OrderLevel
from src.pnl import PnLTracker, utc_day
from src.shadow_exchange import ShadowConfig, ShadowExchange


def test_unfilled_orders_expire_and_do_not_create_positions() -> None:
    ex = ShadowExchange(ShadowConfig(latency_logn_mu_ms=1.0, latency_logn_sigma=0.01), seed=7)
    tracker = PnLTracker()

    order_id = ex.place_order(
        token_id="tok-up",
        price=0.50,
        size=10.0,
        post_only=True,
        decision_ts=100.0,
        q_ref=0.50,
        direction="UP",
        epoch_end=120,
    )

    tracker.ingest_tick(
        {
            "epoch_end": 120,
            "strike": 100.0,
            "P_now": 100.0,
            "execution_actions": [
                {"action": "place", "order_id": order_id, "direction": "UP", "token_id": "tok-up"}
            ],
        },
        ts=100,
    )

    snap = OrderBookSnapshot(
        bids=[OrderLevel(price=0.49, size=10.0)],
        asks=[OrderLevel(price=0.70, size=10.0)],
    )
    fills, _ = ex.process_orderbook(token_id="tok-up", snapshot=snap, now_ts=110.0, tick_size=0.01)
    assert fills == []

    expired, _ = ex.expire_open_orders(epoch_end=120, now_ts=121.0)
    assert len(expired) == 1

    tracker.ingest_tick(
        {
            "epoch_end": 120,
            "strike": 100.0,
            "P_now": 99.0,
            "execution_actions": [{"action": "expired", "order_id": order_id}],
        },
        ts=121,
    )
    tracker.settle_until(121)

    report = tracker.day_report(utc_day(120), now_ts=121, closed=True)
    assert report["settled_fills"] == 0
    assert report["realized_pnl"] == 0.0
