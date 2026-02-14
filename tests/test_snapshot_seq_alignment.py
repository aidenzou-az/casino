from __future__ import annotations

from src.fanout import FanoutHub
from src.shared_collector import SharedMarketSnapshot


def test_snapshot_seq_alignment() -> None:
    hub = FanoutHub(queue_maxsize=2, drop_policy="drop_oldest_keep_latest")
    q1 = hub.register_strategy("A")
    q2 = hub.register_strategy("B")

    snap = SharedMarketSnapshot(
        snapshot_seq=42,
        ts=1_770_000_042,
        market_meta=None,
        p_now=None,
        price_source="rtds_chainlink",
        price_error=None,
        ob_up=None,
        ob_down=None,
        orderbook_source="none",
        collector_ok=False,
        collector_reason="DISCOVERY_FAILED",
        strike_at_epoch_start=None,
        collect_latency_ms=2.0,
    )

    hub.broadcast(snap)
    e1 = q1.get_nowait()
    e2 = q2.get_nowait()
    assert e1.snapshot.snapshot_seq == 42
    assert e2.snapshot.snapshot_seq == 42
