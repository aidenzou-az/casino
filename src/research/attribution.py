from __future__ import annotations

from typing import Any

import polars as pl


def build_funnel(ticks: pl.LazyFrame) -> dict[str, Any]:
    rows = (
        ticks.select(
            [
                pl.len().alias("total_ticks"),
                (pl.col("decision_reason") == "INSIDE_BUFFER").sum().alias("blocked_inside_buffer"),
                (pl.col("decision_reason") == "Q_EXEC_ABOVE_LIMIT_MAX").sum().alias("blocked_qexec"),
                (pl.col("decision").is_in(["ENTER_UP", "ENTER_DOWN"])).sum().alias("enter_signals"),
            ]
        )
        .collect(streaming=True)
        .to_dicts()
    )
    row = rows[0] if rows else {}
    total = int(row.get("total_ticks") or 0)
    inside = int(row.get("blocked_inside_buffer") or 0)
    qexec = int(row.get("blocked_qexec") or 0)
    enters = int(row.get("enter_signals") or 0)
    return {
        "total_ticks": total,
        "blocked_inside_buffer": inside,
        "blocked_qexec": qexec,
        "enter_signals": enters,
        "inside_ratio": (inside / total) if total else 0.0,
        "qexec_ratio": (qexec / total) if total else 0.0,
        "enter_ratio": (enters / total) if total else 0.0,
    }


def order_execution_summary(orders: pl.LazyFrame) -> dict[str, Any]:
    rows = (
        orders.select(
            [
                pl.len().alias("order_events"),
                (pl.col("action") == "fill").sum().alias("fills"),
                (pl.col("action") == "cancel").sum().alias("cancels"),
                (pl.col("action") == "replace").sum().alias("replaces"),
                pl.col("latency_drag_cost_usdc").cast(pl.Float64, strict=False).mean().alias("avg_latency_drag_cost_usdc"),
                pl.col("slippage_cost_usdc").cast(pl.Float64, strict=False).mean().alias("avg_slippage_cost_usdc"),
            ]
        )
        .collect(streaming=True)
        .to_dicts()
    )
    row = rows[0] if rows else {}
    return {
        "order_events": int(row.get("order_events") or 0),
        "fills": int(row.get("fills") or 0),
        "cancels": int(row.get("cancels") or 0),
        "replaces": int(row.get("replaces") or 0),
        "avg_latency_drag_cost_usdc": float(row.get("avg_latency_drag_cost_usdc") or 0.0),
        "avg_slippage_cost_usdc": float(row.get("avg_slippage_cost_usdc") or 0.0),
    }

