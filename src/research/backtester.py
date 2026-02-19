from __future__ import annotations

from dataclasses import dataclass

import polars as pl

from .features import build_signal_frame


@dataclass(frozen=True)
class BacktestParams:
    k_vol_buffer: float
    sigma_floor: float
    m0: float
    est_maker_friction: float
    c_floor: float
    lambda_kelly: float


@dataclass(frozen=True)
class BacktestReport:
    valid_ticks: int
    enter_count: int
    enter_rate: float
    avg_headroom: float
    inside_buffer_ratio: float
    qexec_above_limit_ratio: float


def run_backtest(ticks: pl.LazyFrame, params: BacktestParams) -> BacktestReport:
    frame = build_signal_frame(
        ticks,
        k_vol_buffer=params.k_vol_buffer,
        sigma_floor=params.sigma_floor,
        c_floor=params.c_floor,
        m0=params.m0,
        est_maker_friction=params.est_maker_friction,
    )
    agg = (
        frame.select(
            [
                pl.len().alias("valid_ticks"),
                pl.col("is_enter").sum().alias("enter_count"),
                pl.col("headroom").mean().alias("avg_headroom"),
                pl.col("is_inside_buffer").mean().alias("inside_buffer_ratio"),
                (pl.col("headroom") < 0).mean().alias("qexec_above_limit_ratio"),
            ]
        )
        .collect(streaming=True)
        .to_dicts()
    )
    row = agg[0] if agg else {}
    valid_ticks = int(row.get("valid_ticks") or 0)
    enter_count = int(row.get("enter_count") or 0)
    enter_rate = (enter_count / valid_ticks) if valid_ticks > 0 else 0.0
    return BacktestReport(
        valid_ticks=valid_ticks,
        enter_count=enter_count,
        enter_rate=enter_rate,
        avg_headroom=float(row.get("avg_headroom") or 0.0),
        inside_buffer_ratio=float(row.get("inside_buffer_ratio") or 0.0),
        qexec_above_limit_ratio=float(row.get("qexec_above_limit_ratio") or 0.0),
    )

