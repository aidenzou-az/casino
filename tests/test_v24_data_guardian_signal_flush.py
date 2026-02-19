from __future__ import annotations

import multiprocessing as mp
import os
import signal
import time
from pathlib import Path

import polars as pl

from src.v24.data_guardian import DataGuardian


def test_data_guardian_signal_flush(tmp_path: Path) -> None:
    queue: mp.Queue = mp.Queue(maxsize=10)
    guardian = DataGuardian(
        queue,
        data_lake_root=tmp_path,
        flush_rows=10000,
        flush_sec=3600.0,
    )
    guardian.start()
    assert guardian.pid is not None

    queue.put_nowait({"event_type": "tick_snapshot", "ts": int(time.time()), "strategy_id": "s1", "mode": "phase2"})
    deadline = time.time() + 2.0
    while time.time() < deadline:
        started_files = list((tmp_path / "process_health").glob("dt=*/*.parquet"))
        if started_files:
            break
        time.sleep(0.02)
    os.kill(guardian.pid, signal.SIGTERM)
    guardian.join(timeout=5.0)
    assert not guardian.is_alive()

    files = list((tmp_path / "tick_data").glob("dt=*/*.parquet"))
    assert files, "expected flushed parquet file"
    df = pl.read_parquet(files[0])
    assert df.height >= 1
