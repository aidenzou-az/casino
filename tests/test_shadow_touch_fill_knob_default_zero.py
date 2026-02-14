from __future__ import annotations

from src.orderbook import OrderBookSnapshot, OrderLevel
from src.shadow_exchange import ShadowConfig, ShadowExchange


def test_touch_does_not_fill_when_touch_knob_default_zero() -> None:
    ex = ShadowExchange(
        ShadowConfig(
            latency_logn_mu_ms=1.0,
            latency_logn_sigma=0.01,
            tick_epsilon_mult=1.0,
            p_fill_when_touch=0.0,
        ),
        seed=7,
    )

    order_id = ex.place_order(
        token_id="tok-up",
        price=0.60,
        size=5.0,
        post_only=True,
        decision_ts=0.0,
        q_ref=0.60,
    )

    # Q_exec equals limit (touch band), should not fill when p_fill_when_touch=0.
    snap = OrderBookSnapshot(
        bids=[OrderLevel(price=0.59, size=10.0)],
        asks=[OrderLevel(price=0.60, size=10.0)],
    )

    fills, _ = ex.process_orderbook(token_id="tok-up", snapshot=snap, now_ts=1.0, tick_size=0.01)
    assert fills == []
    assert ex.is_order_open(order_id) is True
