from __future__ import annotations

import asyncio
from pathlib import Path

import src.multi_paper_runner as mpr
from src.config import BotConfig
from src.shared_collector import SharedMarketSnapshot
from src.strategy_runtime import StrategySpec


class _FakeCollector:
    async def start(self) -> None:
        return

    async def stop(self) -> None:
        return

    async def collect_once(self, snapshot_seq: int, now_ts: int | None = None) -> SharedMarketSnapshot:
        return _snapshot(snapshot_seq)


def _snapshot(seq: int) -> SharedMarketSnapshot:
    return SharedMarketSnapshot(
        snapshot_seq=seq,
        ts=1_770_000_000 + seq,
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


def test_strategy_timeout_isolated(tmp_path: Path) -> None:
    async def _run() -> None:
        state: dict[str, dict[str, int]] = {}

        class _FakeRuntime:
            def __init__(self, _base: BotConfig, spec: StrategySpec) -> None:
                self.strategy_id = spec.strategy_id
                state[self.strategy_id] = {"ok": 0, "timeout": 0}

            async def on_snapshot(self, envelope, latest_snapshot_seq: int) -> None:
                if self.strategy_id == "slow":
                    await asyncio.sleep(0.20)
                state[self.strategy_id]["ok"] += 1

            def log_timeout(self, envelope, latest_snapshot_seq: int, timeout_ms: int) -> None:
                state[self.strategy_id]["timeout"] += 1

            async def shutdown(self) -> None:
                return

        original = mpr.StrategyRuntime
        mpr.StrategyRuntime = _FakeRuntime  # type: ignore[assignment]
        try:
            cfg = BotConfig(
                mode="phase2",
                strategy_tick_timeout_ms=50,
                collector_log_path=tmp_path / "collector.jsonl",
            )
            specs = [
                StrategySpec(
                    strategy_id="fast",
                    phase2_engine="legacy",
                    position_sizer_enabled=False,
                    log_path=str(tmp_path / "fast.jsonl"),
                    report_log_path=str(tmp_path / "fast_reports.jsonl"),
                    slack_enabled=False,
                    env_overrides={},
                ),
                StrategySpec(
                    strategy_id="slow",
                    phase2_engine="legacy",
                    position_sizer_enabled=False,
                    log_path=str(tmp_path / "slow.jsonl"),
                    report_log_path=str(tmp_path / "slow_reports.jsonl"),
                    slack_enabled=False,
                    env_overrides={},
                ),
            ]

            runner = mpr.MultiPaperRunner(cfg, specs=specs, collector=_FakeCollector())
            runner.fanout.broadcast(_snapshot(1))

            stop_event = asyncio.Event()
            t1 = asyncio.create_task(
                runner._worker_loop(
                    worker=runner._workers[0],
                    queue=runner.fanout.queue_for("fast"),
                    stop_event=stop_event,
                    timeout_s=0.05,
                )
            )
            t2 = asyncio.create_task(
                runner._worker_loop(
                    worker=runner._workers[1],
                    queue=runner.fanout.queue_for("slow"),
                    stop_event=stop_event,
                    timeout_s=0.05,
                )
            )

            await asyncio.sleep(0.25)
            stop_event.set()
            t1.cancel()
            t2.cancel()
            await asyncio.gather(t1, t2, return_exceptions=True)

            assert state["fast"]["ok"] >= 1
            assert state["fast"]["timeout"] == 0
            assert state["slow"]["timeout"] >= 1
        finally:
            mpr.StrategyRuntime = original  # type: ignore[assignment]

    asyncio.run(_run())
