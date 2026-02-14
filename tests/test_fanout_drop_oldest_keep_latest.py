from __future__ import annotations

from src.fanout import FanoutHub
from src.shared_collector import SharedMarketSnapshot


def _snapshot(seq: int) -> SharedMarketSnapshot:
    return SharedMarketSnapshot(
        snapshot_seq=seq,
        ts=1_770_000_000 + seq,
        market_meta=None,
        p_now=None,
        price_source="rtds_chainlink",
        price_error=None,
        ob_up=None,
        ob_down=None,
        orderbook_source="none",
        collector_ok=False,
        collector_reason="x",
        strike_at_epoch_start=None,
        collect_latency_ms=1.0,
    )


def test_fanout_drop_oldest_keep_latest() -> None:
    hub = FanoutHub(queue_maxsize=2, drop_policy="drop_oldest_keep_latest")
    q = hub.register_strategy("S1")

    hub.broadcast(_snapshot(1))
    hub.broadcast(_snapshot(2))
    envelopes, _ = hub.broadcast(_snapshot(3))

    assert q.qsize() == 2
    assert envelopes["S1"].dropped_oldest_this_tick == 1
    assert envelopes["S1"].dropped_total == 1

    first = q.get_nowait()
    second = q.get_nowait()
    assert first.snapshot.snapshot_seq == 2
    assert second.snapshot.snapshot_seq == 3
