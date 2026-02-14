import json

from src.price_feed import RealBTCProxy


def test_ingest_chainlink_update_message() -> None:
    proxy = RealBTCProxy()
    msg = {
        "topic": "crypto_prices_chainlink",
        "type": "update",
        "payload": {
            "symbol": "btc/usd",
            "timestamp": 1770881816000,
            "value": 67106.56535986581,
        },
    }
    proxy._ingest_rtds_message(json.dumps(msg))
    assert proxy._latest_tick is not None
    assert proxy._latest_tick.ts_ms == 1770881816000
    assert proxy._latest_tick.price == 67106.56535986581


def test_ingest_snapshot_crypto_prices_message() -> None:
    proxy = RealBTCProxy()
    msg = {
        "topic": "crypto_prices",
        "type": "subscribe",
        "payload": {
            "symbol": "btc/usd",
            "data": [
                {"timestamp": 1770881815000, "value": 67106.6803520578},
                {"timestamp": 1770881816000, "value": 67106.56535986581},
            ],
        },
    }
    proxy._ingest_rtds_message(json.dumps(msg))
    assert proxy._latest_tick is not None
    assert proxy._latest_tick.ts_ms == 1770881816000
    assert proxy._history_by_sec[1770881816] == 67106.56535986581
