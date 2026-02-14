from __future__ import annotations

from src.orderbook import OrderBookSnapshot, OrderLevel
from src.shadow_exchange import ShadowConfig, ShadowExchange


def test_shadow_events_include_timestamp_alignment_fields() -> None:
    ex = ShadowExchange(ShadowConfig(latency_logn_mu_ms=1.0, latency_logn_sigma=0.01), seed=7)

    ex.place_order(
        token_id="tok-up",
        price=0.8,
        size=5.0,
        post_only=True,
        decision_ts=1000.0,
        q_ref=0.8,
        direction="UP",
        epoch_end=1800,
    )

    snap = OrderBookSnapshot(
        bids=[OrderLevel(price=0.79, size=50.0)],
        asks=[OrderLevel(price=0.5, size=50.0)],
    )

    fills, logs = ex.process_orderbook(token_id="tok-up", snapshot=snap, now_ts=1005.0, tick_size=0.01)
    assert len(fills) == 1
    assert len(logs) == 1

    row = logs[0].to_row()
    assert row["decision_ts"] == 1000.0
    assert row["shadow_arrival_ts"] >= 1000.0
    assert row["orderbook_ts_used_for_match"] == 1005.0
    assert row["sim_latency_ms"] >= 0.0
