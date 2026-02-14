from __future__ import annotations

import asyncio

import src.multi_paper_runner as mpr
from src.config import BotConfig
from src.shared_collector import SharedMarketSnapshot
from src.strategy_runtime import StrategySpec


class _FakeCollector:
    def __init__(self) -> None:
        self.start_calls = 0
        self.stop_calls = 0

    async def start(self) -> None:
        self.start_calls += 1

    async def stop(self) -> None:
        self.stop_calls += 1

    async def collect_once(self, snapshot_seq: int, now_ts: int | None = None) -> SharedMarketSnapshot:
        return SharedMarketSnapshot(
            snapshot_seq=snapshot_seq,
            ts=1_770_000_100,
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


def test_multi_runner_graceful_shutdown(tmp_path) -> None:
    async def _run() -> None:
        counters = {"on_snapshot": 0, "shutdown": 0}

        class _FakeRuntime:
            def __init__(self, _base: BotConfig, spec: StrategySpec) -> None:
                self.strategy_id = spec.strategy_id

            async def on_snapshot(self, envelope, latest_snapshot_seq: int) -> None:
                counters["on_snapshot"] += 1

            def log_timeout(self, envelope, latest_snapshot_seq: int, timeout_ms: int) -> None:
                return

            async def shutdown(self) -> None:
                counters["shutdown"] += 1

        original = mpr.StrategyRuntime
        mpr.StrategyRuntime = _FakeRuntime  # type: ignore[assignment]
        try:
            collector = _FakeCollector()
            cfg = BotConfig(
                mode="phase2",
                collector_log_path=tmp_path / "collector.jsonl",
                strategy_tick_timeout_ms=500,
            )
            specs = [
                StrategySpec(
                    strategy_id="A",
                    phase2_engine="legacy",
                    position_sizer_enabled=False,
                    log_path=str(tmp_path / "a.jsonl"),
                    report_log_path=str(tmp_path / "a_reports.jsonl"),
                    slack_enabled=False,
                    env_overrides={},
                ),
                StrategySpec(
                    strategy_id="B",
                    phase2_engine="legacy",
                    position_sizer_enabled=False,
                    log_path=str(tmp_path / "b.jsonl"),
                    report_log_path=str(tmp_path / "b_reports.jsonl"),
                    slack_enabled=False,
                    env_overrides={},
                ),
            ]

            runner = mpr.MultiPaperRunner(cfg, specs=specs, collector=collector)
            await runner.run(once=True)

            assert collector.start_calls == 1
            assert collector.stop_calls == 1
            assert counters["on_snapshot"] >= 2
            assert counters["shutdown"] == 2
        finally:
            mpr.StrategyRuntime = original  # type: ignore[assignment]

    asyncio.run(_run())
