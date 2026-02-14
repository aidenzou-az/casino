from __future__ import annotations

from dataclasses import dataclass

import numpy as np


@dataclass(frozen=True)
class DrawdownBounce:
    drawdown_from_high_5m: float
    bounce_from_low_5m: float


def compute_drawdown_bounce(prices: list[float]) -> DrawdownBounce:
    if not prices:
        return DrawdownBounce(drawdown_from_high_5m=0.0, bounce_from_low_5m=0.0)

    now = prices[-1]
    high = max(prices)
    low = min(prices)

    drawdown = max(0.0, high - now)
    bounce = max(0.0, now - low)
    return DrawdownBounce(drawdown_from_high_5m=drawdown, bounce_from_low_5m=bounce)


def regression_slope_per_minute(timestamps: list[int], prices: list[float], window_seconds: int = 300) -> float:
    if len(timestamps) != len(prices):
        raise ValueError("timestamps and prices must have the same length")
    if len(timestamps) < 2:
        return 0.0

    cutoff = timestamps[-1] - window_seconds
    xs: list[float] = []
    ys: list[float] = []
    for ts, px in zip(timestamps, prices):
        if ts >= cutoff:
            xs.append(float(ts))
            ys.append(float(px))

    if len(xs) < 2:
        return 0.0

    x = np.array(xs, dtype=float)
    y = np.array(ys, dtype=float)
    x = (x - x[0]) / 60.0

    slope, _ = np.polyfit(x, y, 1)
    return float(slope)
