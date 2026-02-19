from __future__ import annotations

import multiprocessing as mp
import time

from src.v24.recorder_client import RecorderClient


def test_queue_backpressure_nonblocking() -> None:
    queue: mp.Queue = mp.Queue(maxsize=1)
    client = RecorderClient(queue, enabled=True, strategy_id="s1", mode="phase2")
    queue.put_nowait({"event_type": "tick_snapshot", "ts": 1})

    started = time.perf_counter()
    client.try_enqueue_flat({"event_type": "tick_snapshot", "ts": 2})
    elapsed = time.perf_counter() - started

    assert elapsed < 0.05
    assert client.stats.dropped_total == 1

