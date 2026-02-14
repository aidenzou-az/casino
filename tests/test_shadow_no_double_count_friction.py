from __future__ import annotations

from src.pnl import PnLTracker, utc_day


def test_realized_pnl_uses_explicit_costs_without_double_counting_gate_friction() -> None:
    tracker = PnLTracker()

    tracker.ingest_tick(
        {
            "epoch_end": 120,
            "strike": 100.0,
            "P_now": 100.5,
            "Est_Maker_Friction": 0.2,  # should be ignored when fee_paid_usdc is present
            "execution_actions": [
                {
                    "action": "place",
                    "order_id": "shadow-1",
                    "direction": "UP",
                    "token_id": "tok-up",
                },
                {
                    "action": "fill",
                    "order_id": "shadow-1",
                    "price": 0.6,
                    "size": 10.0,
                    "fee_paid_usdc": 0.2,
                    "slippage_cost_usdc": 0.1,
                    "latency_drag_cost_usdc": 0.05,
                },
            ],
        },
        ts=110,
    )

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

    report = tracker.day_report(utc_day(120), now_ts=121, closed=True)
    # gross = 10*(1-0.6)=4.0 ; net = 4.0 - 0.2 - 0.1 - 0.05 = 3.65
    assert report["pnl_gross_usdc"] == 4.0
    assert report["pnl_net_usdc"] == 3.65
    assert report["realized_pnl"] == 3.65
    assert report["fee_cost"] == 0.2
