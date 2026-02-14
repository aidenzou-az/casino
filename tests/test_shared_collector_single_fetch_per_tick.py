from __future__ import annotations

import asyncio

from src.config import BotConfig
from src.discovery import DiscoveredMarket
from src.orderbook import OrderBookSnapshot, OrderLevel
from src.shared_collector import SharedCollector


class _FakeDiscovery:
    def __init__(self) -> None:
        self.calls = 0

    async def discover_market(self, now_ts: int | None = None) -> DiscoveredMarket | None:
        self.calls += 1
        return DiscoveredMarket(
            slug="btc-updown-15m-1770000900",
            condition_id="c1",
            up_token_id="up",
            down_token_id="down",
            tick_size=0.01,
            min_size=1.0,
            epoch_end_ts=1_770_000_900,
            epoch_start_ts=1_770_000_000,
            strike_hint=None,
            question="q",
            description="",
        )


class _FakeProxy:
    def __init__(self) -> None:
        self.start_calls = 0
        self.stop_calls = 0
        self.price_calls = 0
        self.price_at_calls = 0

    async def start(self) -> None:
        self.start_calls += 1

    async def stop(self) -> None:
        self.stop_calls += 1

    async def get_price(self) -> float:
        self.price_calls += 1
        return 100_000.0

    async def get_price_at(self, ts: int) -> float:
        self.price_at_calls += 1
        return 99_000.0


class _FakeOrderbookClient:
    def __init__(self) -> None:
        self.calls = 0

    async def fetch_orderbook(self, token_id: str) -> OrderBookSnapshot:
        self.calls += 1
        return OrderBookSnapshot(
            bids=[OrderLevel(price=0.49, size=10.0)],
            asks=[OrderLevel(price=0.51, size=10.0)],
        )


def test_shared_collector_single_fetch_per_tick() -> None:
    async def _run() -> None:
        discovery = _FakeDiscovery()
        proxy = _FakeProxy()
        ob_client = _FakeOrderbookClient()

        collector = SharedCollector(
            BotConfig(),
            discovery=discovery,  # type: ignore[arg-type]
            proxy=proxy,  # type: ignore[arg-type]
            orderbook_client=ob_client,  # type: ignore[arg-type]
            now_fn=lambda: 1_770_000_100,
        )

        await collector.start()
        s1 = await collector.collect_once(snapshot_seq=1, now_ts=1_770_000_100)
        s2 = await collector.collect_once(snapshot_seq=2, now_ts=1_770_000_101)
        await collector.stop()

        assert s1.collector_ok is True
        assert s2.collector_ok is True
        assert discovery.calls == 2
        assert proxy.price_calls == 2
        assert ob_client.calls == 4  # up + down for each tick
        assert proxy.start_calls == 1
        assert proxy.stop_calls == 1

    asyncio.run(_run())
