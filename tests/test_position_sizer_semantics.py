from __future__ import annotations

import pytest

from src.orderbook import OrderBookSnapshot, OrderLevel
from src.position_sizer import PositionSizer, SizingInputs


def _snapshot(levels: list[tuple[float, float]]) -> OrderBookSnapshot:
    asks = [OrderLevel(price=p, size=s) for p, s in levels]
    bids = [OrderLevel(price=max(0.001, p - 0.01), size=s) for p, s in levels]
    return OrderBookSnapshot(bids=bids, asks=asks)


def test_risk_usd_semantics_notional_and_loss_budget() -> None:
    sizer = PositionSizer()
    snap = _snapshot([(0.8, 1000.0)])

    result = sizer.size_position(
        SizingInputs(
            p_win=0.95,
            direction="UP",
            token_id="up-token",
            orderbook_direction=snap,
            spread_direction=0.01,
            c_floor=0.02,
            m0=0.01,
            est_taker_fee=0.0,
            est_maker_friction=0.003,
            capital_allocated_usdc=1000.0,
            risk_min_usdc=20.0,
            risk_max_usdc=20.0,
            max_loss_per_trade_usdc=20.0,
            lambda_kelly=0.2,
            edge_min=0.01,
            edge_mid=0.03,
            edge_high=0.05,
            sizing_mode="buckets_only",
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
    assert result.risk_usdc == pytest.approx(20.0)
    assert result.notional_usdc_target == pytest.approx(20.0)
    assert result.shares_final == pytest.approx(25.0)
    assert result.q_exec_final == pytest.approx(0.8)
    assert -float(result.notional_usdc_target or 0.0) == pytest.approx(-20.0)
