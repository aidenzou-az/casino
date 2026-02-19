from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import polars as pl


def scan_tick_data(data_lake_root: Path, *, hours: int = 72) -> pl.LazyFrame:
    cutoff = datetime.now(UTC) - timedelta(hours=max(1, int(hours)))
    return (
        pl.scan_parquet(str(data_lake_root / "tick_data" / "dt=*" / "*.parquet"))
        .with_columns(pl.from_epoch(pl.col("ts")).alias("ts_dt"))
        .filter(pl.col("ts_dt") >= pl.lit(cutoff))
    )


def scan_order_data(data_lake_root: Path, *, hours: int = 72) -> pl.LazyFrame:
    cutoff = datetime.now(UTC) - timedelta(hours=max(1, int(hours)))
    return (
        pl.scan_parquet(str(data_lake_root / "order_data" / "dt=*" / "*.parquet"))
        .with_columns(pl.from_epoch(pl.col("ts")).alias("ts_dt"))
        .filter(pl.col("ts_dt") >= pl.lit(cutoff))
    )


def scan_config_history(data_lake_root: Path, *, hours: int = 168) -> pl.LazyFrame:
    cutoff = datetime.now(UTC) - timedelta(hours=max(1, int(hours)))
    return (
        pl.scan_parquet(str(data_lake_root / "config_history" / "dt=*" / "*.parquet"))
        .with_columns(pl.from_epoch(pl.col("ts")).alias("ts_dt"))
        .filter(pl.col("ts_dt") >= pl.lit(cutoff))
    )
