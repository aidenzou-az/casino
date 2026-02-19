from __future__ import annotations

import multiprocessing as mp
import time
from pathlib import Path

import polars as pl

from src.v24.data_guardian import DataGuardian


def test_data_guardian_shutdown_integrity(tmp_path: Path) -> None:
    queue: mp.Queue = mp.Queue(maxsize=10)
    guardian = DataGuardian(
        queue,
        data_lake_root=tmp_path,
        flush_rows=10000,
        flush_sec=3600.0,
    )
    guardian.start()
    queue.put_nowait({"event_type": "tick_snapshot", "ts": int(time.time()), "strategy_id": "s1", "mode": "phase2"})
    queue.put_nowait(None)
    guardian.join(timeout=5.0)
    assert not guardian.is_alive()

    files = list((tmp_path / "process_health").glob("dt=*/*.parquet"))
    assert files, "expected process health parquet file"
    reasons: set[str] = set()
    for path in files:
        df = pl.read_parquet(path)
        if "reason" in df.columns:
            reasons.update(df.get_column("reason").drop_nulls().to_list())
    assert "shutdown_flush_summary" in reasons
