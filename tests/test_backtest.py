from __future__ import annotations

from src.calibration.backtest import generate_backtest_rows, rolling_sigma_1m
from src.config import BotConfig


def test_rolling_sigma_positive_for_variable_prices() -> None:
    prices = [100.0 + (i * 0.1) + ((-1) ** i) * 0.05 for i in range(80)]
    sigma = rolling_sigma_1m(prices, window=60)
    assert sigma > 0.0


def test_generate_backtest_rows_has_required_fields_and_units() -> None:
    cfg = BotConfig()
    start = 1_770_000_000
    bars = [(start + i * 60, 100000.0 + i * 2.0 + ((-1) ** i) * 5.0) for i in range(180)]

    rows = generate_backtest_rows(bars=bars, cfg=cfg)
    assert len(rows) == len(bars)

    prev_ts = 0
    for row in rows:
        assert row["event_type"] == "epoch"
        assert "decision" in row
        assert "decision_reason" in row
        assert "spread_up" in row and 0.0 <= row["spread_up"] <= 1.0
        assert "spread_down" in row and 0.0 <= row["spread_down"] <= 1.0
        assert "q_exec_up" in row and 0.0 <= row["q_exec_up"] <= 1.0
        assert "q_exec_down" in row and 0.0 <= row["q_exec_down"] <= 1.0
        assert "est_slippage_up" in row and 0.0 <= row["est_slippage_up"] <= 1.0
        assert "est_slippage_down" in row and 0.0 <= row["est_slippage_down"] <= 1.0
        assert row["timestamps"] >= prev_ts
        prev_ts = row["timestamps"]
