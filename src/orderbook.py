from __future__ import annotations

import asyncio
import json
import math
from dataclasses import dataclass
from typing import Iterable
from urllib.parse import urlencode
from urllib.request import Request, urlopen


@dataclass(frozen=True)
class OrderLevel:
    price: float
    size: float


@dataclass(frozen=True)
class OrderBookSnapshot:
    bids: list[OrderLevel]
    asks: list[OrderLevel]


def spread(snapshot: OrderBookSnapshot) -> float:
    if not snapshot.bids or not snapshot.asks:
        return math.inf
    best_bid = snapshot.bids[0].price
    best_ask = snapshot.asks[0].price
    return max(0.0, best_ask - best_bid)


def q_exec_from_levels(levels: Iterable[OrderLevel], size: float) -> float:
    if size <= 0:
        raise ValueError("size must be > 0")

    remaining = size
    notional = 0.0
    for level in levels:
        if level.size <= 0:
            continue
        take = min(remaining, level.size)
        notional += take * level.price
        remaining -= take
        if remaining <= 1e-12:
            break

    if remaining > 1e-12:
        return math.inf
    return notional / size


def q_exec(snapshot: OrderBookSnapshot, size: float, side: str = "buy") -> float:
    if side.lower() == "buy":
        asks = sorted(snapshot.asks, key=lambda x: x.price)
        return q_exec_from_levels(asks, size)

    if side.lower() == "sell":
        bids = sorted(snapshot.bids, key=lambda x: x.price, reverse=True)
        return q_exec_from_levels(bids, size)

    raise ValueError("side must be 'buy' or 'sell'")


def estimate_slippage(snapshot: OrderBookSnapshot, size: float, side: str = "buy") -> float:
    q = q_exec(snapshot, size=size, side=side)
    if not math.isfinite(q):
        return math.inf

    if side.lower() == "buy":
        if not snapshot.asks:
            return math.inf
        best = min(snapshot.asks, key=lambda x: x.price).price
        return max(0.0, q - best)

    if not snapshot.bids:
        return math.inf
    best = max(snapshot.bids, key=lambda x: x.price).price
    return max(0.0, best - q)


class PolymarketOrderBookClient:
    def __init__(self, base_url: str = "https://clob.polymarket.com", timeout_s: float = 10.0) -> None:
        self.base_url = base_url.rstrip("/")
        self.timeout_s = timeout_s

    async def fetch_orderbook(self, token_id: str) -> OrderBookSnapshot:
        payload = await asyncio.to_thread(self._fetch_json, "/book", {"token_id": token_id})
        return parse_orderbook_payload(payload)

    def _fetch_json(self, path: str, params: dict[str, str]) -> dict:
        query = urlencode(params)
        url = f"{self.base_url}{path}?{query}"
        req = Request(url, headers={"User-Agent": "Mozilla/5.0 codex-bot"})
        with urlopen(req, timeout=self.timeout_s) as resp:  # nosec B310 - user-configurable trusted endpoint
            raw = resp.read().decode("utf-8")
        parsed = json.loads(raw)
        if not isinstance(parsed, dict):
            raise ValueError("Unexpected orderbook payload")
        return parsed


def parse_orderbook_payload(payload: dict) -> OrderBookSnapshot:
    bids = [_parse_level(v) for v in payload.get("bids", [])]
    asks = [_parse_level(v) for v in payload.get("asks", [])]
    bids = [x for x in bids if x is not None]
    asks = [x for x in asks if x is not None]
    bids_sorted = sorted(bids, key=lambda x: x.price, reverse=True)
    asks_sorted = sorted(asks, key=lambda x: x.price)
    return OrderBookSnapshot(bids=bids_sorted, asks=asks_sorted)


def _parse_level(raw: object) -> OrderLevel | None:
    if isinstance(raw, dict):
        price = raw.get("price")
        size = raw.get("size")
    elif isinstance(raw, (list, tuple)) and len(raw) >= 2:
        price = raw[0]
        size = raw[1]
    else:
        return None

    try:
        p = float(price)
        s = float(size)
    except (TypeError, ValueError):
        return None
    if p <= 0 or s <= 0:
        return None
    return OrderLevel(price=p, size=s)
