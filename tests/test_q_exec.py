import math

import pytest

from src.orderbook import OrderBookSnapshot, OrderLevel, q_exec


def test_q_exec_weighted_average_matches_manual_book_walk() -> None:
    ob = OrderBookSnapshot(
        bids=[OrderLevel(price=0.47, size=100)],
        asks=[
            OrderLevel(price=0.50, size=40),
            OrderLevel(price=0.52, size=30),
            OrderLevel(price=0.55, size=50),
        ],
    )

    # size=60 consumes 40@0.50 + 20@0.52
    manual = (40 * 0.50 + 20 * 0.52) / 60
    assert q_exec(ob, size=60, side="buy") == pytest.approx(manual)


def test_q_exec_inf_if_insufficient_depth() -> None:
    ob = OrderBookSnapshot(
        bids=[OrderLevel(price=0.47, size=10)],
        asks=[OrderLevel(price=0.50, size=5)],
    )
    assert math.isinf(q_exec(ob, size=10, side="buy"))
