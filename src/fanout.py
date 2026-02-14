from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass

from .shared_collector import SharedMarketSnapshot


@dataclass(frozen=True)
class ConsumerTelemetry:
    snapshot_seq: int
    queue_depth_before: int
    queue_depth_after: int
    dropped_oldest_this_tick: int
    dropped_total: int
    lag_ticks: int
    consume_latency_ms: float
    timed_out: bool


@dataclass(frozen=True)
class FanoutEnvelope:
    snapshot: SharedMarketSnapshot
    strategy_id: str
    queue_depth_before: int
    queue_depth_after: int
    dropped_oldest_this_tick: int
    dropped_total: int
    enqueued_ts_ms: int


class FanoutHub:
    def __init__(self, *, queue_maxsize: int = 2, drop_policy: str = "drop_oldest_keep_latest") -> None:
        if queue_maxsize <= 0:
            raise ValueError("queue_maxsize must be > 0")
        if drop_policy != "drop_oldest_keep_latest":
            raise ValueError("unsupported drop_policy")

        self.queue_maxsize = queue_maxsize
        self.drop_policy = drop_policy
        self._queues: dict[str, asyncio.Queue[FanoutEnvelope]] = {}
        self._dropped_totals: dict[str, int] = {}
        self.latest_snapshot_seq: int = 0

    def register_strategy(self, strategy_id: str) -> asyncio.Queue[FanoutEnvelope]:
        q: asyncio.Queue[FanoutEnvelope] = asyncio.Queue(maxsize=self.queue_maxsize)
        self._queues[strategy_id] = q
        self._dropped_totals[strategy_id] = 0
        return q

    def queue_for(self, strategy_id: str) -> asyncio.Queue[FanoutEnvelope]:
        return self._queues[strategy_id]

    def dropped_totals(self) -> dict[str, int]:
        return dict(self._dropped_totals)

    def broadcast(self, snapshot: SharedMarketSnapshot) -> tuple[dict[str, FanoutEnvelope], float]:
        started = time.perf_counter()
        self.latest_snapshot_seq = snapshot.snapshot_seq

        out: dict[str, FanoutEnvelope] = {}
        now_ms = int(time.time() * 1000)
        for strategy_id, q in self._queues.items():
            depth_before = q.qsize()
            dropped = 0
            if q.full():
                try:
                    q.get_nowait()
                    q.task_done()
                except asyncio.QueueEmpty:
                    pass
                dropped = 1
                self._dropped_totals[strategy_id] = self._dropped_totals.get(strategy_id, 0) + 1

            envelope = FanoutEnvelope(
                snapshot=snapshot,
                strategy_id=strategy_id,
                queue_depth_before=depth_before,
                queue_depth_after=q.qsize() + 1,
                dropped_oldest_this_tick=dropped,
                dropped_total=self._dropped_totals.get(strategy_id, 0),
                enqueued_ts_ms=now_ms,
            )
            q.put_nowait(envelope)
            out[strategy_id] = envelope

        elapsed_ms = (time.perf_counter() - started) * 1000.0
        return out, elapsed_ms
