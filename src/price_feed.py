from __future__ import annotations

import asyncio
import json
import time
from collections import deque
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any
from urllib.parse import urlencode
from urllib.request import Request, urlopen

import websockets


@dataclass(frozen=True)
class PriceSource:
    name: str
    url: str


@dataclass(frozen=True)
class PriceTick:
    ts_ms: int
    price: float


class RealBTCProxy:
    """BTC proxy service.

    Priority:
    1) RTDS Chainlink `crypto_prices_chainlink` feed
    2) HTTP failover sources (Binance/Coinbase/Kraken)
    """

    def __init__(
        self,
        timeout_s: float = 2.0,
        *,
        rtds_url: str = "wss://ws-live-data.polymarket.com",
        rtds_symbol: str = "btc/usd",
        rtds_max_stale_s: float = 5.0,
    ) -> None:
        self.timeout_s = timeout_s
        self.rtds_url = rtds_url
        self.rtds_symbol = rtds_symbol.lower()
        self.rtds_max_stale_s = rtds_max_stale_s

        self.sources = [
            PriceSource(name="binance", url="https://api.binance.com/api/v3/ticker/price?symbol=BTCUSDT"),
            PriceSource(name="coinbase", url="https://api.coinbase.com/v2/prices/BTC-USD/spot"),
            PriceSource(name="kraken", url="https://api.kraken.com/0/public/Ticker?pair=XBTUSD"),
        ]

        self._latest_tick: PriceTick | None = None
        self._history_by_sec: dict[int, float] = {}
        self._history_order: deque[int] = deque(maxlen=4_000)
        self._rtds_task: asyncio.Task[None] | None = None
        self._rtds_running = False
        self._price_event = asyncio.Event()

    async def start(self) -> None:
        if self._rtds_task is not None:
            return
        self._rtds_running = True
        self._rtds_task = asyncio.create_task(self._run_rtds_loop(), name="rtds-chainlink-btc")

    async def stop(self) -> None:
        self._rtds_running = False
        if self._rtds_task is not None:
            self._rtds_task.cancel()
            try:
                await self._rtds_task
            except asyncio.CancelledError:
                pass
            self._rtds_task = None

    async def get_price(self) -> float:
        tick = self._latest_tick
        now = time.time()
        if tick is not None:
            age_s = now - (tick.ts_ms / 1000.0)
            if age_s <= self.rtds_max_stale_s:
                return tick.price

        # If RTDS task is running but no fresh price yet, wait briefly.
        if self._rtds_task is not None:
            try:
                await asyncio.wait_for(self._price_event.wait(), timeout=min(1.0, self.timeout_s))
                tick2 = self._latest_tick
                if tick2 is not None:
                    age_s2 = now - (tick2.ts_ms / 1000.0)
                    if age_s2 <= self.rtds_max_stale_s:
                        return tick2.price
            except TimeoutError:
                pass

        last_error: Exception | None = None
        for source in self.sources:
            try:
                payload = await asyncio.to_thread(self._fetch_json, source.url)
                price = self._parse_http_price(source.name, payload)
                if price > 0:
                    return price
            except Exception as exc:  # noqa: BLE001 - source failover
                last_error = exc

        if last_error is not None:
            raise RuntimeError(f"All BTC proxy sources failed: {last_error}")
        raise RuntimeError("All BTC proxy sources failed")

    async def get_price_at(self, ts: int) -> float:
        sec = int(ts)
        if sec in self._history_by_sec:
            return self._history_by_sec[sec]
        if (sec - 1) in self._history_by_sec:
            return self._history_by_sec[sec - 1]
        if (sec + 1) in self._history_by_sec:
            return self._history_by_sec[sec + 1]

        ts_ms = sec * 1000
        last_error: Exception | None = None

        # Binance 1m candle open at epoch boundary.
        try:
            q = urlencode(
                {
                    "symbol": "BTCUSDT",
                    "interval": "1m",
                    "startTime": str(ts_ms),
                    "endTime": str(ts_ms + 60_000),
                    "limit": "1",
                }
            )
            payload = await asyncio.to_thread(self._fetch_json, f"https://api.binance.com/api/v3/klines?{q}")
            if isinstance(payload, list) and payload:
                row = payload[0]
                if isinstance(row, list) and len(row) > 1:
                    return float(row[1])
        except Exception as exc:  # noqa: BLE001
            last_error = exc

        # Coinbase fallback.
        try:
            start = datetime.fromtimestamp(sec, tz=UTC).isoformat().replace("+00:00", "Z")
            end = datetime.fromtimestamp(sec + 60, tz=UTC).isoformat().replace("+00:00", "Z")
            q = urlencode({"granularity": "60", "start": start, "end": end})
            payload = await asyncio.to_thread(
                self._fetch_json,
                f"https://api.exchange.coinbase.com/products/BTC-USD/candles?{q}",
            )
            if isinstance(payload, list) and payload:
                row = payload[0]
                if isinstance(row, list) and len(row) >= 4:
                    return float(row[3])
        except Exception as exc:  # noqa: BLE001
            last_error = exc

        if last_error is not None:
            raise RuntimeError(f"Historical strike fetch failed: {last_error}")
        raise RuntimeError("Historical strike fetch failed")

    async def _run_rtds_loop(self) -> None:
        backoff_s = 1.0
        while self._rtds_running:
            try:
                async with websockets.connect(
                    self.rtds_url,
                    ping_interval=20,
                    ping_timeout=20,
                    close_timeout=5,
                    max_queue=1024,
                ) as ws:
                    await ws.send(json.dumps(self._subscribe_payload(self.rtds_symbol)))
                    backoff_s = 1.0

                    while self._rtds_running:
                        raw = await ws.recv()
                        self._ingest_rtds_message(raw)
            except asyncio.CancelledError:
                raise
            except Exception:
                await asyncio.sleep(backoff_s)
                backoff_s = min(backoff_s * 2.0, 10.0)

    @staticmethod
    def _subscribe_payload(symbol: str) -> dict[str, Any]:
        return {
            "action": "subscribe",
            "subscriptions": [
                {
                    "topic": "crypto_prices_chainlink",
                    "type": "*",
                    "filters": json.dumps({"symbol": symbol}),
                }
            ],
        }

    def _ingest_rtds_message(self, raw: str | bytes) -> None:
        if isinstance(raw, bytes):
            raw = raw.decode("utf-8", errors="ignore")
        try:
            msg = json.loads(raw)
        except json.JSONDecodeError:
            return

        topic = str(msg.get("topic", ""))
        payload = msg.get("payload")

        # Snapshot frame may come on topic=crypto_prices with payload.data list.
        if topic == "crypto_prices" and isinstance(payload, dict):
            symbol = str(payload.get("symbol", "")).lower()
            if symbol and symbol != self.rtds_symbol:
                return
            data = payload.get("data")
            if isinstance(data, list):
                for row in data:
                    if not isinstance(row, dict):
                        continue
                    self._record_tick(row.get("timestamp"), row.get("value"))
            return

        if topic == "crypto_prices_chainlink" and isinstance(payload, dict):
            symbol = str(payload.get("symbol", "")).lower()
            if symbol and symbol != self.rtds_symbol:
                return
            self._record_tick(payload.get("timestamp"), payload.get("value"))

    def _record_tick(self, ts_ms_raw: Any, price_raw: Any) -> None:
        try:
            ts_ms = int(ts_ms_raw)
            price = float(price_raw)
        except (TypeError, ValueError):
            return
        if ts_ms <= 0 or price <= 0:
            return

        self._latest_tick = PriceTick(ts_ms=ts_ms, price=price)
        sec = ts_ms // 1000
        if sec not in self._history_by_sec:
            self._history_order.append(sec)
        self._history_by_sec[sec] = price

        # Keep bounded history map synced to deque maxlen.
        while len(self._history_by_sec) > self._history_order.maxlen:
            oldest = self._history_order.popleft()
            self._history_by_sec.pop(oldest, None)

        self._price_event.set()
        # keep event usable for future waits
        self._price_event = asyncio.Event()

    def _fetch_json(self, url: str) -> Any:
        req = Request(url, headers={"User-Agent": "Mozilla/5.0 codex-bot"})
        with urlopen(req, timeout=self.timeout_s) as resp:  # nosec B310 - fixed HTTPS sources
            raw = resp.read().decode("utf-8")
        return json.loads(raw)

    @staticmethod
    def _parse_http_price(source: str, payload: Any) -> float:
        if source == "binance" and isinstance(payload, dict):
            return float(payload.get("price", 0.0))

        if source == "coinbase" and isinstance(payload, dict):
            data = payload.get("data", {})
            if isinstance(data, dict):
                return float(data.get("amount", 0.0))

        if source == "kraken" and isinstance(payload, dict):
            result = payload.get("result", {})
            if isinstance(result, dict) and result:
                pair = next(iter(result.values()))
                if isinstance(pair, dict):
                    c = pair.get("c")
                    if isinstance(c, list) and c:
                        return float(c[0])

        raise ValueError(f"Unsupported payload for source {source}")
