from __future__ import annotations

from src.orderbook import OrderBookSnapshot, OrderLevel
from src.position_sizer import PositionSizer, SizingInputs


def test_gate_fail_retries_once_with_shrunk_risk_then_passes() -> None:
    sizer = PositionSizer()
    snap = OrderBookSnapshot(
        bids=[OrderLevel(price=0.49, size=10), OrderLevel(price=0.74, size=20), OrderLevel(price=0.94, size=100)],
        asks=[OrderLevel(price=0.50, size=10), OrderLevel(price=0.75, size=20), OrderLevel(price=0.95, size=100)],
    )

    result = sizer.size_position(
        SizingInputs(
            p_win=0.78,
            direction="UP",
            token_id="up-token",
            orderbook_direction=snap,
            spread_direction=0.01,
            c_floor=0.02,
            m0=0.01,
            est_taker_fee=0.0,
            est_maker_friction=0.003,
            capital_allocated_usdc=1000.0,
            risk_min_usdc=10.0,
            risk_max_usdc=40.0,
            max_loss_per_trade_usdc=40.0,
            lambda_kelly=0.2,
            edge_min=0.01,
            edge_mid=0.03,
            edge_high=0.05,
            sizing_mode="buckets_only",
            qexec_iter_max=5,
            qexec_iter_tol=0.01,
            qexec_retry_scale=0.5,
            qexec_retry_max=1,
            nonconverge_policy="epoch_safe_mode",
            tick_size=0.01,
            min_size=0.1,
            slippage_gate_mode="from_qexec",
        )
    )

    assert result.ok is True
    assert result.retry_used == 1
    assert result.costs is not None
    assert (result.q_exec_final or 1.0) <= result.costs.limit_max
