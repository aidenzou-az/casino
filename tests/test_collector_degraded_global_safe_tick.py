from __future__ import annotations

import asyncio
import json
from pathlib import Path

from src.config import BotConfig
from src.fanout import FanoutEnvelope
from src.shared_collector import SharedMarketSnapshot
from src.strategy_runtime import StrategyRuntime, StrategySpec


def test_collector_degraded_global_safe_tick(tmp_path: Path) -> None:
    async def _run() -> None:
        spec = StrategySpec(
            strategy_id="S1",
            phase2_engine="legacy",
            position_sizer_enabled=False,
            log_path=str(tmp_path / "bot.jsonl"),
            report_log_path=str(tmp_path / "reports.jsonl"),
            slack_enabled=False,
            env_overrides={},
        )
        runtime = StrategyRuntime(BotConfig(mode="phase2"), spec)

        snap = SharedMarketSnapshot(
            snapshot_seq=5,
            ts=1_770_000_005,
            market_meta=None,
            p_now=None,
            price_source="rtds_chainlink",
            price_error=None,
            ob_up=None,
            ob_down=None,
            orderbook_source="none",
            collector_ok=False,
            collector_reason="DISCOVERY_FAILED",
            strike_at_epoch_start=None,
            collect_latency_ms=1.0,
        )
        env = FanoutEnvelope(
            snapshot=snap,
            strategy_id="S1",
            queue_depth_before=0,
            queue_depth_after=1,
            dropped_oldest_this_tick=0,
            dropped_total=0,
            enqueued_ts_ms=1_770_000_005_000,
        )

        await runtime.on_snapshot(env, latest_snapshot_seq=5)
        await runtime.shutdown()

        rows = [json.loads(line) for line in (tmp_path / "bot.jsonl").read_text(encoding="utf-8").splitlines()]
        epoch = next(r for r in rows if r.get("event_type") == "epoch")
        assert epoch["decision"] == "SAFE_MODE"
        assert epoch["decision_reason"] == "COLLECTOR_DEGRADED"
        assert epoch["collector_ok"] is False

    asyncio.run(_run())
