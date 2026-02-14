from __future__ import annotations

import pytest

from src.orderbook import OrderBookSnapshot, OrderLevel
from src.position_sizer import PositionSizer, SizingInputs


def test_risk_budget_never_exceeds_max_loss_cap() -> None:
    sizer = PositionSizer()
    snap = OrderBookSnapshot(
        bids=[OrderLevel(price=0.29, size=1000)],
        asks=[OrderLevel(price=0.30, size=1000)],
    )

    result = sizer.size_position(
        SizingInputs(
            p_win=0.99,
            direction="UP",
            token_id="up-token",
            orderbook_direction=snap,
            spread_direction=0.01,
            c_floor=0.02,
            m0=0.01,
            est_taker_fee=0.0,
            est_maker_friction=0.003,
            capital_allocated_usdc=10000.0,
            risk_min_usdc=5.0,
            risk_max_usdc=50.0,
            max_loss_per_trade_usdc=15.0,
            lambda_kelly=0.2,
            edge_min=0.01,
            edge_mid=0.03,
            edge_high=0.05,
            sizing_mode="pure_kelly",
            qexec_iter_max=5,
            qexec_iter_tol=0.01,
            qexec_retry_scale=0.8,
            qexec_retry_max=1,
            nonconverge_policy="epoch_safe_mode",
            tick_size=0.01,
            min_size=1.0,
            slippage_gate_mode="from_qexec",
        )
    )

    assert result.ok is True
    assert result.risk_usdc == pytest.approx(15.0)
    assert result.notional_usdc_target == pytest.approx(result.risk_usdc)
    assert float(result.risk_usdc or 0.0) <= 15.0
