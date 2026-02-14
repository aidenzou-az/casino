from __future__ import annotations

from src.pnl import PnLTracker, utc_day


def test_pnl_tracker_settles_fill_on_epoch_close() -> None:
    tracker = PnLTracker()

    tracker.ingest_tick(
        {
            "epoch_end": 120,
            "strike": 100.0,
            "P_now": 100.5,
            "Est_Maker_Friction": 0.01,
            "execution_actions": [
                {
                    "action": "place",
                    "order_id": "paper-1",
                    "direction": "UP",
                    "token_id": "tok-up",
                },
                {
                    "action": "fill",
                    "order_id": "paper-1",
                    "price": 0.6,
                    "size": 10.0,
                },
            ],
        },
        ts=110,
    )

    assert tracker.settled_fill_count() == 0

    tracker.ingest_tick(
        {
            "epoch_end": 120,
            "strike": 100.0,
            "P_now": 101.0,
            "execution_actions": [],
        },
        ts=121,
    )
    tracker.settle_until(121)

    day = utc_day(120)
    report = tracker.day_report(day, now_ts=121, closed=True)

    expected_pnl = (10.0 * (1.0 - 0.6)) - (10.0 * 0.6 * 0.01)
    assert report["settled_fills"] == 1
    assert report["wins"] == 1
    assert report["realized_pnl"] == expected_pnl
    assert report["fee_cost"] == 0.06


def test_pnl_tracker_counts_unresolved_fill() -> None:
    tracker = PnLTracker()
    tracker.ingest_tick(
        {
            "epoch_end": 200,
            "strike": 100.0,
            "P_now": 100.0,
            "execution_actions": [
                {
                    "action": "place",
                    "order_id": "paper-2",
                    "direction": "DOWN",
                    "token_id": "tok-down",
                },
                {
                    "action": "fill",
                    "order_id": "paper-2",
                    "price": 0.7,
                    "size": 5.0,
                },
            ],
        },
        ts=150,
    )

    report = tracker.day_report(utc_day(150), now_ts=150, closed=False)
    assert report["settled_fills"] == 0
    assert report["unresolved_fills"] == 1
    assert report["unresolved_cost"] == 3.5
