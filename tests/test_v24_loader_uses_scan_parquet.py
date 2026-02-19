from __future__ import annotations

from pathlib import Path

import polars as pl

from src.research.loader import scan_config_history, scan_order_data, scan_tick_data


def test_loader_uses_scan_parquet(monkeypatch) -> None:
    calls: list[str] = []

    def fake_scan(path: str) -> pl.LazyFrame:
        calls.append(path)
        return pl.LazyFrame({"ts": [1], "event_type": ["tick_snapshot"]})

    monkeypatch.setattr(pl, "scan_parquet", fake_scan)
    root = Path("/tmp/fake")
    scan_tick_data(root, hours=72)
    scan_order_data(root, hours=72)
    scan_config_history(root, hours=72)
    assert len(calls) == 3
    assert "tick_data" in calls[0]
    assert "order_data" in calls[1]
    assert "config_history" in calls[2]

