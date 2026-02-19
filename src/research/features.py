from __future__ import annotations

import polars as pl


def build_signal_frame(
    ticks: pl.LazyFrame,
    *,
    k_vol_buffer: float,
    sigma_floor: float,
    c_floor: float,
    m0: float,
    est_maker_friction: float,
) -> pl.LazyFrame:
    safe_sigma = max(1e-8, float(sigma_floor))
    safe_k = max(0.0, float(k_vol_buffer))
    safe_c_floor = max(0.0, float(c_floor))
    safe_m0 = max(0.0, float(m0))
    safe_friction = max(0.0, float(est_maker_friction))

    lf = ticks.with_columns(
        [
            pl.col("p_now").cast(pl.Float64, strict=False).alias("p_now"),
            pl.col("strike").cast(pl.Float64, strict=False).alias("strike"),
            pl.col("m_eff").cast(pl.Float64, strict=False).fill_null(0.25).clip(lower_bound=0.25).alias("m_eff"),
            pl.col("sigma_used")
            .cast(pl.Float64, strict=False)
            .fill_null(safe_sigma)
            .clip(lower_bound=safe_sigma)
            .alias("sigma_used"),
            pl.col("q_exec_size")
            .cast(pl.Float64, strict=False)
            .fill_null(pl.col("q_exec_final").cast(pl.Float64, strict=False))
            .alias("q_exec"),
            pl.col("spread").cast(pl.Float64, strict=False).fill_null(0.0).clip(lower_bound=0.0).alias("spread"),
            pl.col("decision").cast(pl.Utf8, strict=False).fill_null("").alias("decision"),
            pl.col("decision_reason").cast(pl.Utf8, strict=False).fill_null("").alias("decision_reason"),
            pl.col("p_win").cast(pl.Float64, strict=False).fill_null(0.5).clip(0.0, 1.0).alias("p_win"),
        ]
    )

    return lf.with_columns(
        [
            (
                pl.col("spread")
                + pl.lit(max(0.0, safe_friction))
            ).alias("c_dynamic"),
            pl.max_horizontal(pl.lit(safe_c_floor), pl.col("spread") + pl.lit(safe_friction)).alias("c_final"),
        ]
    ).with_columns(
        [
            (pl.col("p_win") - (pl.col("c_final") + pl.lit(safe_m0))).alias("limit_max"),
            (pl.col("p_now") - pl.col("strike")).abs().alias("abs_dist"),
            (
                pl.col("sigma_used")
                * pl.col("p_now")
                * pl.col("m_eff").sqrt()
                * pl.lit(safe_k)
            ).alias("buffer_vol"),
        ]
    ).with_columns(
        [
            (pl.col("buffer_vol") + pl.col("abs_dist") * 0.0).alias("buffer"),
            (pl.col("limit_max") - pl.col("q_exec")).alias("headroom"),
            (pl.col("decision").is_in(["ENTER_UP", "ENTER_DOWN"])).alias("is_enter"),
            (pl.col("decision_reason") == "INSIDE_BUFFER").alias("is_inside_buffer"),
        ]
    )

