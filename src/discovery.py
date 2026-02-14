from __future__ import annotations

import asyncio
import json
import re
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Protocol
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from .utils_time import epoch_candidates, floor_to_epoch


@dataclass(frozen=True)
class DiscoveredMarket:
    slug: str
    condition_id: str
    up_token_id: str
    down_token_id: str
    tick_size: float
    min_size: float
    epoch_end_ts: int
    epoch_start_ts: int | None = None
    question: str = ""
    description: str = ""
    strike_hint: float | None = None


class MarketDataSource(Protocol):
    async def list_markets(self) -> list[dict[str, Any]]:
        ...

    async def get_market_by_slug(self, slug: str) -> dict[str, Any] | None:
        ...


class PolymarketMarketDataSource:
    """Official API source via Polymarket Gamma API."""

    def __init__(self, base_url: str = "https://gamma-api.polymarket.com", timeout_s: float = 10.0):
        self.base_url = base_url.rstrip("/")
        self.timeout_s = timeout_s

    async def list_markets(self) -> list[dict[str, Any]]:
        params = {
            "active": "true",
            "closed": "false",
            "limit": "500",
        }
        payload = await asyncio.to_thread(self._fetch_json, "/markets", params)
        if isinstance(payload, list):
            return payload
        return []

    async def get_market_by_slug(self, slug: str) -> dict[str, Any] | None:
        payload = await asyncio.to_thread(self._fetch_json, "/markets", {"slug": slug, "limit": "10"})
        if not isinstance(payload, list):
            return None
        for item in payload:
            if str(item.get("slug", "")) == slug:
                return item
        return None

    def _fetch_json(self, path: str, params: dict[str, str]) -> Any:
        query = urlencode(params)
        url = f"{self.base_url}{path}?{query}"
        req = Request(url, headers={"User-Agent": "Mozilla/5.0 codex-bot"})
        with urlopen(req, timeout=self.timeout_s) as resp:  # nosec B310 - trusted endpoint configurable by user
            raw = resp.read().decode("utf-8")
        return json.loads(raw)


class MarketDiscovery:
    def __init__(
        self,
        source: MarketDataSource,
        slug_prefix: str = "btc-updown-15m-",
        epoch_seconds: int = 900,
    ) -> None:
        self.source = source
        self.slug_prefix = slug_prefix
        self.epoch_seconds = epoch_seconds

    async def discover_market(self, now_ts: int | None = None) -> DiscoveredMarket | None:
        now = int(time.time()) if now_ts is None else now_ts

        primary = await self._discover_from_market_list(now)
        if primary is not None:
            return primary

        return await self._discover_by_slug_fallback(now)

    async def _discover_from_market_list(self, now_ts: int) -> DiscoveredMarket | None:
        markets = await self.source.list_markets()
        parsed: list[DiscoveredMarket] = []
        for market in markets:
            dm = self._parse_candidate_market(market, now_ts)
            if dm is not None:
                parsed.append(dm)

        if not parsed:
            return None
        return self._select_best_market(parsed, now_ts)

    async def _discover_by_slug_fallback(self, now_ts: int) -> DiscoveredMarket | None:
        candidates = epoch_candidates(now_ts, self.epoch_seconds)
        slugs = [f"{self.slug_prefix}{epoch_id}" for epoch_id in candidates]

        valid: list[DiscoveredMarket] = []
        for slug in slugs:
            market = await self.source.get_market_by_slug(slug)
            if market is None:
                continue
            dm = self._parse_candidate_market(market, now_ts)
            if dm is not None:
                valid.append(dm)

        if not valid:
            return None
        return self._select_best_market(valid, now_ts)

    def _select_best_market(self, candidates: list[DiscoveredMarket], now_ts: int) -> DiscoveredMarket:
        base = floor_to_epoch(now_ts, self.epoch_seconds)
        current_end = base + self.epoch_seconds
        next_end = current_end + self.epoch_seconds

        def score(m: DiscoveredMarket) -> tuple[int, int]:
            if m.epoch_end_ts == current_end:
                return (0, m.epoch_end_ts)
            if m.epoch_end_ts == next_end:
                return (1, m.epoch_end_ts)
            if m.epoch_end_ts > now_ts:
                return (2, m.epoch_end_ts)
            return (3, -m.epoch_end_ts)

        return min(candidates, key=score)

    def _parse_candidate_market(self, market: dict[str, Any], now_ts: int) -> DiscoveredMarket | None:
        slug = str(market.get("slug", ""))
        if not slug.startswith(self.slug_prefix):
            return None

        if not self._is_tradable(market):
            return None

        epoch_end_ts = self._extract_epoch_end(market, slug)
        if epoch_end_ts is None:
            return None

        if not self._is_epoch_aligned(epoch_end_ts, now_ts):
            return None

        condition_id = str(market.get("conditionId") or market.get("condition_id") or "")
        if not condition_id:
            return None

        up_token_id, down_token_id = self._extract_up_down_tokens(market)
        if not up_token_id or not down_token_id:
            return None

        tick_size = float(
            market.get("minimum_tick_size")
            or market.get("tickSize")
            or market.get("tick_size")
            or market.get("orderPriceMinTickSize")
            or 0.001
        )
        min_size = float(
            market.get("minimum_order_size")
            or market.get("minOrderSize")
            or market.get("min_size")
            or market.get("orderMinSize")
            or 1.0
        )
        question = str(market.get("question", ""))
        description = str(market.get("description", ""))
        strike_hint = _extract_strike_hint(market)
        epoch_start_ts = self._extract_epoch_start(market, epoch_end_ts)

        return DiscoveredMarket(
            slug=slug,
            condition_id=condition_id,
            up_token_id=up_token_id,
            down_token_id=down_token_id,
            tick_size=tick_size,
            min_size=min_size,
            epoch_end_ts=epoch_end_ts,
            epoch_start_ts=epoch_start_ts,
            question=question,
            description=description,
            strike_hint=strike_hint,
        )

    @staticmethod
    def _is_tradable(market: dict[str, Any]) -> bool:
        active = _as_bool(market.get("active", True))
        closed = _as_bool(market.get("closed", False)) or _as_bool(market.get("archived", False))
        accepts = _as_bool(
            market.get("acceptingOrders", market.get("accepting_orders", market.get("enableOrderBook", True)))
        )
        return active and accepts and not closed

    def _is_epoch_aligned(self, epoch_end_ts: int, now_ts: int) -> bool:
        if epoch_end_ts % self.epoch_seconds != 0:
            return False
        base = floor_to_epoch(now_ts, self.epoch_seconds)
        # Accept current/adjacent window to tolerate slight listing lag.
        return (base - self.epoch_seconds) <= epoch_end_ts <= (base + 2 * self.epoch_seconds)

    @staticmethod
    def _extract_epoch_end(market: dict[str, Any], slug: str) -> int | None:
        for key in ("end_timestamp", "endTs", "end", "endDate", "end_date_iso"):
            if key not in market:
                continue
            value = market[key]
            ts = _parse_ts(value)
            if ts is not None:
                return ts

        suffix = slug.split("-")[-1]
        if suffix.isdigit():
            return int(suffix)
        return None

    def _extract_epoch_start(self, market: dict[str, Any], epoch_end_ts: int) -> int | None:
        for key in ("eventStartTime", "startTime", "event_start_time", "startDate", "start_date_iso"):
            if key not in market:
                continue
            ts = _parse_ts(market.get(key))
            if ts is not None:
                return ts

        events = market.get("events")
        if isinstance(events, list) and events:
            event = events[0]
            if isinstance(event, dict):
                for key in ("startTime", "eventStartTime", "startDate"):
                    if key in event:
                        ts = _parse_ts(event.get(key))
                        if ts is not None:
                            return ts

        return epoch_end_ts - self.epoch_seconds

    @staticmethod
    def _extract_up_down_tokens(market: dict[str, Any]) -> tuple[str, str]:
        tokens = market.get("tokens")
        if isinstance(tokens, list) and len(tokens) >= 2:
            up = ""
            down = ""
            for token in tokens:
                outcome = str(token.get("outcome", "")).lower()
                token_id = str(token.get("token_id") or token.get("tokenId") or "")
                if not token_id:
                    continue
                if "up" in outcome:
                    up = token_id
                if "down" in outcome:
                    down = token_id
            if up and down:
                return up, down

        clob_token_ids = market.get("clobTokenIds") or market.get("clob_token_ids")
        outcomes = market.get("outcomes")
        token_ids = _to_list(clob_token_ids)
        outcome_list = [str(v).lower() for v in _to_list(outcomes)]

        if len(token_ids) >= 2:
            if len(outcome_list) >= 2:
                mapping = dict(zip(outcome_list, token_ids))
                up = mapping.get("up", "")
                down = mapping.get("down", "")
                if up and down:
                    return up, down
            return str(token_ids[0]), str(token_ids[1])

        return "", ""


def _to_list(value: Any) -> list[Any]:
    if value is None:
        return []
    if isinstance(value, list):
        return value
    if isinstance(value, str):
        try:
            parsed = json.loads(value)
            if isinstance(parsed, list):
                return parsed
        except json.JSONDecodeError:
            pass
    return []


def _parse_ts(value: Any) -> int | None:
    if value is None:
        return None
    if isinstance(value, (int, float)):
        return int(value)
    if isinstance(value, str):
        if value.isdigit():
            return int(value)
        try:
            dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            return int(dt.timestamp())
        except ValueError:
            return None
    return None


def _extract_strike_hint(market: dict[str, Any]) -> float | None:
    for key in ("strike", "strikePrice", "strike_price", "initialPrice", "openPrice", "opening_price"):
        if key in market:
            strike = _to_float(market.get(key))
            if strike is not None and strike > 0:
                return strike

    text = " ".join(
        str(v)
        for v in (
            market.get("question", ""),
            market.get("description", ""),
            market.get("groupItemTitle", ""),
        )
    )
    # Capture numbers like $97,500 or 97500.5
    for match in re.finditer(r"\$?\s*([0-9]{2,3}(?:,[0-9]{3})+(?:\.[0-9]+)?|[0-9]{4,}(?:\.[0-9]+)?)", text):
        value = match.group(1).replace(",", "")
        strike = _to_float(value)
        if strike is not None and strike > 0:
            return strike
    return None


def _to_float(value: Any) -> float | None:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _as_bool(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    if isinstance(value, str):
        normalized = value.strip().lower()
        if normalized in {"true", "1", "yes", "y"}:
            return True
        if normalized in {"false", "0", "no", "n"}:
            return False
    return bool(value)
