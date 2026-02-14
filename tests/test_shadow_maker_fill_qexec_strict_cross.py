from __future__ import annotations

from src.orderbook import OrderBookSnapshot, OrderLevel
from src.shadow_exchange import ShadowConfig, ShadowExchange


def test_maker_fill_requires_strict_qexec_cross_not_best_ask_touch() -> None:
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
        price=0.51,
        size=10.0,
        post_only=True,
        decision_ts=0.0,
        q_ref=0.50,
    )

    # best ask is 0.50 (touches), but Q_exec(10) is much worse due to depth.
    snap = OrderBookSnapshot(
        bids=[OrderLevel(price=0.49, size=5.0), OrderLevel(price=0.10, size=50.0)],
        asks=[OrderLevel(price=0.50, size=5.0), OrderLevel(price=0.90, size=50.0)],
    )

    fills, logs = ex.process_orderbook(token_id="tok-up", snapshot=snap, now_ts=1.0, tick_size=0.01)

    assert fills == []
    assert ex.is_order_open(order_id) is True
    assert logs and logs[-1].order_state == "OPEN"
