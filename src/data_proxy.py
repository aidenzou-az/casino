from __future__ import annotations

import asyncio
import math
import time
from collections import deque
from dataclasses import dataclass
from typing import Awaitable, Callable

import numpy as np


@dataclass(frozen=True)
class SigmaSnapshot:
    sigma_1s: float
    sigma_1m: float
    sigma_used: float


class ProxyPriceWindow:
    """Maintains 1s resampled proxy prices and computes sigma from log returns."""

    def __init__(self, sigma_floor: float, maxlen_seconds: int = 600) -> None:
        self.sigma_floor = sigma_floor
        self.maxlen_seconds = maxlen_seconds
        self._bars: deque[tuple[int, float]] = deque(maxlen=maxlen_seconds)

    def add_tick(self, price: float, ts: float | None = None) -> None:
        if price <= 0:
            return

        now_sec = int(time.time() if ts is None else ts)
        if not self._bars:
            self._bars.append((now_sec, price))
            return

        last_sec, last_price = self._bars[-1]
        if now_sec == last_sec:
            self._bars[-1] = (now_sec, price)
            return

        if now_sec > last_sec + 1:
            for sec in range(last_sec + 1, now_sec):
                self._bars.append((sec, last_price))

        self._bars.append((now_sec, price))

    def latest_price(self) -> float | None:
        if not self._bars:
            return None
        return self._bars[-1][1]

    def last_prices(self, n: int) -> list[float]:
        return [p for _, p in list(self._bars)[-n:]]

    def sigma(self, returns_window: int = 60) -> SigmaSnapshot:
        prices = self.last_prices(returns_window + 1)
        if len(prices) < 3:
            return SigmaSnapshot(sigma_1s=0.0, sigma_1m=0.0, sigma_used=self.sigma_floor)

        arr = np.array(prices, dtype=float)
        log_returns = np.diff(np.log(arr))
        if log_returns.size == 0:
            return SigmaSnapshot(sigma_1s=0.0, sigma_1m=0.0, sigma_used=self.sigma_floor)

        sigma_1s = float(np.std(log_returns))
        sigma_1m = sigma_1s * math.sqrt(60.0)
        sigma_used = max(sigma_1m, self.sigma_floor)
        return SigmaSnapshot(sigma_1s=sigma_1s, sigma_1m=sigma_1m, sigma_used=sigma_used)


class AsyncProxyFetcher:
    """Generic async polling wrapper around a user-provided proxy-price callable."""

    def __init__(
        self,
        fetch_price: Callable[[], Awaitable[float]],
        poll_interval_s: float = 1.0,
    ) -> None:
        self.fetch_price = fetch_price
        self.poll_interval_s = poll_interval_s
        self._running = False

    async def run(self, on_price: Callable[[float, float], Awaitable[None] | None]) -> None:
        self._running = True
        while self._running:
            ts = time.time()
            price = await self.fetch_price()
            if price > 0:
                result = on_price(price, ts)
                if asyncio.iscoroutine(result):
                    await result
            await asyncio.sleep(self.poll_interval_s)

    def stop(self) -> None:
        self._running = False
