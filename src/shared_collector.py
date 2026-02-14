from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Callable

from .config import BotConfig
from .discovery import DiscoveredMarket, MarketDiscovery, PolymarketMarketDataSource
from .orderbook import OrderBookSnapshot, PolymarketOrderBookClient
from .price_feed import RealBTCProxy


@dataclass(frozen=True)
class MarketMeta:
    slug: str
    condition_id: str
    up_token_id: str
    down_token_id: str
    tick_size: float
    min_size: float
    epoch_end_ts: int
    epoch_start_ts: int | None
    strike_hint: float | None
    question: str


@dataclass(frozen=True)
class SharedMarketSnapshot:
    snapshot_seq: int
    ts: int
    market_meta: MarketMeta | None
    p_now: float | None
    price_source: str
    price_error: str | None
    ob_up: OrderBookSnapshot | None
    ob_down: OrderBookSnapshot | None
    orderbook_source: str
    collector_ok: bool
    collector_reason: str | None
    strike_at_epoch_start: float | None
    collect_latency_ms: float


class SharedCollector:
    def __init__(
        self,
        config: BotConfig,
        *,
        discovery: MarketDiscovery | None = None,
        proxy: RealBTCProxy | None = None,
        orderbook_client: PolymarketOrderBookClient | None = None,
        now_fn: Callable[[], float] | None = None,
    ) -> None:
        self.config = config
        self.discovery = discovery or MarketDiscovery(
            source=PolymarketMarketDataSource(base_url=config.market_api_base),
            slug_prefix=config.slug_prefix,
            epoch_seconds=config.epoch_seconds,
        )
        self.proxy = proxy or RealBTCProxy(
            timeout_s=config.price_source_timeout_s,
            rtds_url=config.rtds_url,
            rtds_symbol=config.rtds_symbol,
            rtds_max_stale_s=config.rtds_max_stale_s,
        )
        self.orderbook_client = orderbook_client or PolymarketOrderBookClient(base_url=config.clob_api_base)
        self.now_fn = now_fn or time.time

        self._last_good_price: float | None = None
        self._strike_at_start_cache: dict[int, float] = {}

    async def start(self) -> None:
        await self.proxy.start()

    async def stop(self) -> None:
        await self.proxy.stop()

    async def collect_once(self, snapshot_seq: int, now_ts: int | None = None) -> SharedMarketSnapshot:
        started = time.perf_counter()
        now = int(self.now_fn()) if now_ts is None else int(now_ts)

        market: DiscoveredMarket | None = None
        p_now: float | None = None
        price_source = "rtds_chainlink"
        price_error: str | None = None
        ob_up: OrderBookSnapshot | None = None
        ob_down: OrderBookSnapshot | None = None
        orderbook_source = "none"
        collector_ok = True
        collector_reason: str | None = None

        try:
            market = await self.discovery.discover_market(now_ts=now)
        except Exception as exc:  # noqa: BLE001 - collector fail should not crash runner
            collector_ok = False
            collector_reason = f"DISCOVERY_ERROR:{exc}"

        if collector_ok and market is None:
            collector_ok = False
            collector_reason = "DISCOVERY_FAILED"

        if collector_ok:
            try:
                p_now = await self.proxy.get_price()
                self._last_good_price = p_now
            except Exception as exc:  # noqa: BLE001 - stale fallback when possible
                if self._last_good_price is None:
                    collector_ok = False
                    collector_reason = f"PROXY_UNAVAILABLE:{exc}"
                else:
                    p_now = self._last_good_price
                    price_source = "stale_last_good"
                    price_error = str(exc)

        if collector_ok and market is not None:
            try:
                ob_up = await self.orderbook_client.fetch_orderbook(market.up_token_id)
                ob_down = await self.orderbook_client.fetch_orderbook(market.down_token_id)
                orderbook_source = "clob"
            except Exception as exc:  # noqa: BLE001 - single source failure means degraded tick
                collector_ok = False
                collector_reason = f"ORDERBOOK_ERROR:{exc}"

        strike_at_epoch_start = None
        if market is not None and p_now is not None:
            strike_at_epoch_start = await self._strike_price_at_epoch_start(market, p_now)

        elapsed_ms = (time.perf_counter() - started) * 1000.0
        return SharedMarketSnapshot(
            snapshot_seq=snapshot_seq,
            ts=now,
            market_meta=None if market is None else _to_meta(market),
            p_now=p_now,
            price_source=price_source,
            price_error=price_error,
            ob_up=ob_up,
            ob_down=ob_down,
            orderbook_source=orderbook_source,
            collector_ok=collector_ok,
            collector_reason=collector_reason,
            strike_at_epoch_start=strike_at_epoch_start,
            collect_latency_ms=elapsed_ms,
        )

    async def _strike_price_at_epoch_start(self, market: DiscoveredMarket, p_now: float) -> float | None:
        if market.strike_hint is not None and market.strike_hint > 0:
            return market.strike_hint

        if market.epoch_start_ts is None:
            return p_now

        cached = self._strike_at_start_cache.get(market.epoch_end_ts)
        if cached is not None:
            return cached

        try:
            value = await self.proxy.get_price_at(market.epoch_start_ts)
        except Exception:
            value = p_now
        self._strike_at_start_cache[market.epoch_end_ts] = value
        return value


def _to_meta(market: DiscoveredMarket) -> MarketMeta:
    return MarketMeta(
        slug=market.slug,
        condition_id=market.condition_id,
        up_token_id=market.up_token_id,
        down_token_id=market.down_token_id,
        tick_size=market.tick_size,
        min_size=market.min_size,
        epoch_end_ts=market.epoch_end_ts,
        epoch_start_ts=market.epoch_start_ts,
        strike_hint=market.strike_hint,
        question=market.question,
    )
