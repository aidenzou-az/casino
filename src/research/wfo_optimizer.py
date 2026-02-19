from __future__ import annotations

import argparse
import json
import time
from dataclasses import asdict
from pathlib import Path
from typing import Any

from ..config import BotConfig
from ..v24.runtime_qos import lower_process_priority
from .attribution import build_funnel, order_execution_summary
from .backtester import BacktestParams, run_backtest
from .loader import scan_order_data, scan_tick_data
from .reporting import build_slack_summary, write_json, write_text


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="V2.4 Polars WFO optimizer")
    parser.add_argument("--window-hours", type=int, default=72)
    parser.add_argument("--step-hours", type=int, default=4)
    parser.add_argument("--out-dir", type=Path, default=Path("logs/v24_research"))
    parser.add_argument("--data-lake-root", type=Path, default=None)
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    cfg = BotConfig.from_env()
    lower_process_priority(10)

    data_lake_root = args.data_lake_root or cfg.data_lake_root
    ticks = scan_tick_data(data_lake_root, hours=args.window_hours)
    orders = scan_order_data(data_lake_root, hours=args.window_hours)

    grid = _default_grid(cfg)
    results: list[dict[str, Any]] = []
    best: dict[str, Any] | None = None
    for params in grid:
        bt = run_backtest(ticks, params)
        feasible = bt.valid_ticks >= cfg.wfo_min_valid_ticks and (0.10 <= bt.enter_rate <= 0.20)
        score = bt.avg_headroom - (0.5 * bt.qexec_above_limit_ratio) - (0.3 * bt.inside_buffer_ratio)
        row = {
            "params": asdict(params),
            "metrics": asdict(bt),
            "feasible": feasible,
            "score": score,
        }
        results.append(row)
        if feasible and (best is None or row["score"] > best["score"]):
            best = row

    if best is None:
        best = {
            "params": asdict(grid[0]),
            "metrics": asdict(run_backtest(ticks, grid[0])),
            "feasible": False,
            "score": -1e9,
        }

    funnel = build_funnel(ticks)
    exec_summary = order_execution_summary(orders)
    out_dir = args.out_dir / time.strftime("run_%Y%m%dT%H%M%SZ", time.gmtime())
    out_dir.mkdir(parents=True, exist_ok=True)

    candidate = _to_candidate_config(best["params"])
    write_json(out_dir / "candidate_config.json", candidate)
    write_json(
        out_dir / "wfo_report.json",
        {
            "generated_at": int(time.time()),
            "window_hours": args.window_hours,
            "step_hours": args.step_hours,
            "grid_size": len(grid),
            "best": best,
            "results_top20": sorted(results, key=lambda x: x["score"], reverse=True)[:20],
        },
    )
    write_json(out_dir / "attribution_report.json", {"funnel": funnel, "execution": exec_summary})
    write_text(
        out_dir / "slack_summary.txt",
        build_slack_summary(
            window_hours=args.window_hours,
            report={"backtest": best["metrics"], "funnel": funnel, "execution": exec_summary},
        )
        + "\n",
    )
    print(json.dumps({"run_dir": str(out_dir), "candidate": str(out_dir / "candidate_config.json")}, ensure_ascii=False))


def _default_grid(cfg: BotConfig) -> list[BacktestParams]:
    ks = [max(0.2, cfg.k_vol_buffer - 0.5), cfg.k_vol_buffer, cfg.k_vol_buffer + 0.5]
    sigmas = [max(1e-5, cfg.sigma_floor * 0.8), cfg.sigma_floor, cfg.sigma_floor * 1.2]
    m0s = [max(0.001, cfg.m0 * 0.8), cfg.m0, cfg.m0 * 1.2]
    frictions = [max(0.0001, cfg.est_maker_friction * 0.8), cfg.est_maker_friction, cfg.est_maker_friction * 1.2]
    lambdas = [max(0.05, cfg.lambda_kelly * 0.5), cfg.lambda_kelly, min(1.0, cfg.lambda_kelly * 1.5)]
    out: list[BacktestParams] = []
    for k in ks:
        for sigma in sigmas:
            for m0 in m0s:
                for friction in frictions:
                    for lam in lambdas:
                        out.append(
                            BacktestParams(
                                k_vol_buffer=float(k),
                                sigma_floor=float(sigma),
                                m0=float(m0),
                                est_maker_friction=float(friction),
                                c_floor=float(cfg.c_floor),
                                lambda_kelly=float(lam),
                            )
                        )
    return out


def _to_candidate_config(params: dict[str, Any]) -> dict[str, Any]:
    return {
        "version": "v24_candidate",
        "params": {
            "BOT_K": params.get("k_vol_buffer"),
            "BOT_SIGMA_FLOOR": params.get("sigma_floor"),
            "BOT_M0": params.get("m0"),
            "BOT_EST_MAKER_FRICTION": params.get("est_maker_friction"),
            "BOT_C_FLOOR": params.get("c_floor"),
            "BOT_LAMBDA_KELLY": params.get("lambda_kelly"),
        },
    }


if __name__ == "__main__":
    main()

