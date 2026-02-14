from __future__ import annotations

import asyncio
import json
import signal
import time
from dataclasses import dataclass
from pathlib import Path

from .config import BotConfig
from .fanout import FanoutHub
from .logger import JsonlLogger
from .shared_collector import SharedCollector
from .strategy_runtime import StrategyRuntime, StrategySpec


@dataclass(frozen=True)
class _WorkerCtx:
    strategy_id: str
    runtime: StrategyRuntime


class MultiPaperRunner:
    def __init__(
        self,
        config: BotConfig,
        *,
        specs: list[StrategySpec] | None = None,
        collector: SharedCollector | None = None,
        fanout: FanoutHub | None = None,
    ) -> None:
        self.config = config
        self.specs = specs or load_strategy_specs(config.multi_profiles_path)
        self.collector = collector or SharedCollector(config)
        self.fanout = fanout or FanoutHub(
            queue_maxsize=config.fanout_queue_maxsize,
            drop_policy=config.consumer_drop_policy,
        )
        self.collector_logger = JsonlLogger(config.collector_log_path)

        self._workers: list[_WorkerCtx] = []
        self._tasks: list[asyncio.Task[None]] = []
        for spec in self.specs:
            runtime = StrategyRuntime(config, spec)
            self.fanout.register_strategy(spec.strategy_id)
            self._workers.append(_WorkerCtx(strategy_id=spec.strategy_id, runtime=runtime))

    async def run(self, once: bool = False) -> None:
        stop_event = asyncio.Event()

        def _request_stop() -> None:
            stop_event.set()

        loop = asyncio.get_running_loop()
        for sig in (signal.SIGINT, signal.SIGTERM):
            try:
                loop.add_signal_handler(sig, _request_stop)
            except NotImplementedError:
                pass

        await self.collector.start()
        try:
            timeout_s = max(0.05, self.config.strategy_tick_timeout_ms / 1000.0)
            for worker in self._workers:
                q = self.fanout.queue_for(worker.strategy_id)
                task = asyncio.create_task(
                    self._worker_loop(
                        worker=worker,
                        queue=q,
                        stop_event=stop_event,
                        timeout_s=timeout_s,
                    ),
                    name=f"strategy-worker-{worker.strategy_id}",
                )
                self._tasks.append(task)

            snapshot_seq = 0
            while not stop_event.is_set():
                snapshot_seq += 1
                snapshot = await self.collector.collect_once(snapshot_seq=snapshot_seq)
                envelopes, broadcast_ms = self.fanout.broadcast(snapshot)

                self.collector_logger.log(
                    "collector_tick",
                    {
                        "snapshot_seq": snapshot.snapshot_seq,
                        "ts": snapshot.ts,
                        "collector_ok": snapshot.collector_ok,
                        "collector_reason": snapshot.collector_reason,
                        "collect_latency_ms": snapshot.collect_latency_ms,
                        "broadcast_latency_ms": broadcast_ms,
                        "fanout_dropped_by_strategy": {
                            sid: env.dropped_total for sid, env in envelopes.items()
                        },
                        "fanout_queue_depth_by_strategy": {
                            sid: env.queue_depth_after for sid, env in envelopes.items()
                        },
                        "strategy_count": len(self._workers),
                    },
                )

                if once:
                    await self._join_once(timeout_s=timeout_s)
                    break

                await asyncio.sleep(self.config.decision_interval_s)
        finally:
            stop_event.set()
            for task in self._tasks:
                task.cancel()
            await asyncio.gather(*self._tasks, return_exceptions=True)

            for worker in self._workers:
                await worker.runtime.shutdown()

            self.collector_logger.log(
                "shutdown",
                {
                    "strategy_count": len(self._workers),
                    "snapshot_seq": self.fanout.latest_snapshot_seq,
                },
            )
            await self.collector.stop()

    async def _join_once(self, timeout_s: float) -> None:
        for worker in self._workers:
            q = self.fanout.queue_for(worker.strategy_id)
            try:
                await asyncio.wait_for(q.join(), timeout=max(0.5, timeout_s * 2.0))
            except TimeoutError:
                continue

    async def _worker_loop(
        self,
        *,
        worker: _WorkerCtx,
        queue: asyncio.Queue,
        stop_event: asyncio.Event,
        timeout_s: float,
    ) -> None:
        while not stop_event.is_set():
            try:
                envelope = await asyncio.wait_for(queue.get(), timeout=0.2)
            except TimeoutError:
                continue
            except asyncio.CancelledError:
                break

            try:
                await asyncio.wait_for(
                    worker.runtime.on_snapshot(
                        envelope=envelope,
                        latest_snapshot_seq=self.fanout.latest_snapshot_seq,
                    ),
                    timeout=timeout_s,
                )
            except TimeoutError:
                worker.runtime.log_timeout(
                    envelope=envelope,
                    latest_snapshot_seq=self.fanout.latest_snapshot_seq,
                    timeout_ms=self.config.strategy_tick_timeout_ms,
                )
            finally:
                queue.task_done()


async def run_multi_with_restarts(config: BotConfig, once: bool) -> None:
    if once:
        runner = MultiPaperRunner(config)
        await runner.run(once=True)
        return

    crash_logger = JsonlLogger(config.collector_log_path)
    backoff_s = 1.0
    while True:
        runner = MultiPaperRunner(config)
        try:
            await runner.run(once=False)
            return
        except Exception as exc:  # noqa: BLE001
            crash_logger.log(
                "runtime_crash",
                {
                    "error": str(exc),
                    "restart_in_s": backoff_s,
                },
            )
            await asyncio.sleep(backoff_s)
            backoff_s = min(backoff_s * 2.0, 30.0)


def load_strategy_specs(path: Path) -> list[StrategySpec]:
    if not path.exists():
        raise FileNotFoundError(f"profiles not found: {path}")

    payload = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise ValueError("profiles file must be a JSON object")

    rows = payload.get("strategies")
    if not isinstance(rows, list) or not rows:
        raise ValueError("profiles file must contain non-empty strategies list")

    out: list[StrategySpec] = []
    seen: set[str] = set()
    for raw in rows:
        if not isinstance(raw, dict):
            continue
        strategy_id = str(raw.get("strategy_id") or "").strip()
        if (not strategy_id) or strategy_id in seen:
            continue

        phase2_engine = str(raw.get("phase2_engine") or "legacy").lower()
        if phase2_engine not in {"legacy", "shadow_v23"}:
            raise ValueError(f"invalid phase2_engine for {strategy_id}: {phase2_engine}")

        overrides_raw = raw.get("env_overrides") or {}
        overrides: dict[str, str | float | int | bool] = {}
        if isinstance(overrides_raw, dict):
            for key, value in overrides_raw.items():
                if isinstance(value, (str, float, int, bool)):
                    overrides[str(key)] = value

        spec = StrategySpec(
            strategy_id=strategy_id,
            phase2_engine=phase2_engine,
            position_sizer_enabled=bool(raw.get("position_sizer_enabled", False)),
            log_path=str(raw.get("log_path") or f"logs/bot_{strategy_id}.jsonl"),
            report_log_path=str(raw.get("report_log_path") or f"logs/reports_{strategy_id}.jsonl"),
            slack_enabled=bool(raw.get("slack_enabled", False)),
            env_overrides=overrides,
        )
        out.append(spec)
        seen.add(strategy_id)

    if not out:
        raise ValueError("no valid strategy specs parsed")
    return out
