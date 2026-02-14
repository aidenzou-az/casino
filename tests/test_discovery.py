import asyncio

from src.discovery import MarketDiscovery


class FakeSource:
    def __init__(self, markets: list[dict], by_slug: dict[str, dict] | None = None) -> None:
        self.markets = markets
        self.by_slug = by_slug or {}

    async def list_markets(self) -> list[dict]:
        return self.markets

    async def get_market_by_slug(self, slug: str) -> dict | None:
        return self.by_slug.get(slug)


def _market(slug: str, epoch_end: int, active: bool = True) -> dict:
    return {
        "slug": slug,
        "active": active,
        "closed": False,
        "acceptingOrders": True,
        "conditionId": f"cond-{slug}",
        "end": epoch_end,
        "tickSize": 0.001,
        "minOrderSize": 1,
        "tokens": [
            {"outcome": "Up", "token_id": f"up-{slug}"},
            {"outcome": "Down", "token_id": f"down-{slug}"},
        ],
    }


def test_discovery_selects_newest_active_market() -> None:
    now = 1_770_878_050
    markets = [
        _market("btc-updown-15m-1770877800", epoch_end=1_770_877_800, active=True),
        _market("btc-updown-15m-1770878700", epoch_end=1_770_878_700, active=True),
        _market("btc-updown-15m-1770879600", epoch_end=1_770_879_600, active=False),
    ]
    source = FakeSource(markets=markets)
    discovery = MarketDiscovery(source=source)

    out = asyncio.run(discovery.discover_market(now_ts=now))
    assert out is not None
    assert out.slug == "btc-updown-15m-1770878700"
    assert out.up_token_id == "up-btc-updown-15m-1770878700"
    assert out.down_token_id == "down-btc-updown-15m-1770878700"


def test_discovery_fallback_slug_stepping() -> None:
    now = 1_770_878_050
    base = (now // 900) * 900
    fallback_slug = f"btc-updown-15m-{base + 900}"
    source = FakeSource(
        markets=[],
        by_slug={
            fallback_slug: _market(fallback_slug, epoch_end=base + 900, active=True),
        },
    )
    discovery = MarketDiscovery(source=source)

    out = asyncio.run(discovery.discover_market(now_ts=now))
    assert out is not None
    assert out.slug == fallback_slug


def test_discovery_prefers_current_epoch_over_next_when_both_tradable() -> None:
    now = 1_770_880_839
    base = (now // 900) * 900
    current_end = base + 900
    next_end = current_end + 900
    markets = [
        _market(f"btc-updown-15m-{base}", epoch_end=current_end, active=True),
        _market(f"btc-updown-15m-{base + 900}", epoch_end=next_end, active=True),
    ]
    source = FakeSource(markets=markets)
    discovery = MarketDiscovery(source=source)

    out = asyncio.run(discovery.discover_market(now_ts=now))
    assert out is not None
    assert out.epoch_end_ts == current_end
