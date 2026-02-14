from __future__ import annotations

import argparse
import json
import math
import statistics
import time
from pathlib import Path
from typing import Any
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from ..config import BotConfig
from ..decision import DecisionInputs, DecisionOutcome, evaluate_entry
from ..features import compute_drawdown_bounce, regression_slope_per_minute
from ..model import win_probability
from ..orderbook import OrderBookSnapshot, OrderLevel, estimate_slippage, q_exec, spread
from ..utils_time import floor_to_epoch, minutes_remaining
from .types import CalibrationSpec


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Generate historical backtest ticks for calibration")
    parser.add_argument("--hours", type=int, default=72)
    parser.add_argument("--output-path", type=Path, default=Path("logs/backtest/bot_backtest.jsonl"))
    parser.add_argument("--timeout-s", type=float, default=10.0)

    parser.add_argument("--run-calibration", action="store_true")
    parser.add_argument("--calibration-output", type=Path, default=Path("logs/calibration"))
    parser.add_argument("--objective", type=str, default="fills")
    parser.add_argument("--enter-low", type=float, default=0.10)
    parser.add_argument("--enter-high", type=float, default=0.20)
    parser.add_argument("--scope", type=str, default="full", choices=["full", "buffer_only", "buffer_exec"])
    parser.add_argument("--workers", type=int, default=4)
    parser.add_argument("--seed", type=int, default=7)
    parser.add_argument("--candidates", type=int, default=1200)
    parser.add_argument("--top-k-per-worker", type=int, default=30)
    return parser.parse_args()


def run_backtest(hours: int, output_path: Path, timeout_s: float = 10.0) -> dict[str, Any]:
    if hours <= 0:
        raise ValueError("hours must be > 0")

    now_ts = int(time.time())
    start_ts = now_ts - (hours * 3600)
    bars = fetch_binance_1m_close(start_ts=start_ts, end_ts=now_ts, timeout_s=timeout_s)
    if len(bars) < 10:
        raise RuntimeError("Not enough historical bars fetched for backtest")

    cfg = BotConfig.from_env()
    rows = generate_backtest_rows(bars=bars, cfg=cfg)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    with output_path.open("w", encoding="utf-8") as f:
        for row in rows:
            f.write(json.dumps(row, sort_keys=True) + "\n")

    summary = {
        "output_path": str(output_path),
        "bars": len(bars),
        "rows": len(rows),
        "start_ts": rows[0]["timestamps"] if rows else None,
        "end_ts": rows[-1]["timestamps"] if rows else None,
    }
    return summary


def fetch_binance_1m_close(*, start_ts: int, end_ts: int, timeout_s: float = 10.0) -> list[tuple[int, float]]:
    if end_ts <= start_ts:
        return []

    out: list[tuple[int, float]] = []
    cur_ms = start_ts * 1000
    end_ms = end_ts * 1000

    while cur_ms < end_ms:
        params = {
            "symbol": "BTCUSDT",
            "interval": "1m",
            "startTime": str(cur_ms),
            "endTime": str(end_ms),
            "limit": "1000",
        }
        query = urlencode(params)
        url = f"https://api.binance.com/api/v3/klines?{query}"

        req = Request(url, headers={"User-Agent": "Mozilla/5.0 codex-bot"})
        with urlopen(req, timeout=timeout_s) as resp:  # nosec B310 - fixed HTTPS API endpoint
            payload = json.loads(resp.read().decode("utf-8"))

        if not isinstance(payload, list) or not payload:
            break

        last_open_ms = cur_ms
        for row in payload:
            if not isinstance(row, list) or len(row) < 5:
                continue
            open_ms = int(row[0])
            close_px = float(row[4])
            if close_px <= 0:
                continue
            out.append((open_ms // 1000, close_px))
            last_open_ms = open_ms

        cur_ms = last_open_ms + 60_000
        if len(payload) < 1000:
            break

    dedup: dict[int, float] = {}
    for ts, px in out:
        dedup[ts] = px

    ordered = sorted(dedup.items(), key=lambda x: x[0])
    return ordered


def generate_backtest_rows(*, bars: list[tuple[int, float]], cfg: BotConfig) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    price_history: list[float] = []
    ts_history: list[int] = []
    strike_by_epoch: dict[int, float] = {}

    for ts, p_now in bars:
        if p_now <= 0:
            continue

        epoch_start = floor_to_epoch(ts, cfg.epoch_seconds)
        epoch_end = epoch_start + cfg.epoch_seconds

        strike = strike_by_epoch.get(epoch_end)
        if strike is None:
            strike = p_now
            strike_by_epoch[epoch_end] = strike

        price_history.append(p_now)
        ts_history.append(ts)

        sigma_1m = rolling_sigma_1m(price_history, window=60)
        sigma_1s = sigma_1m / math.sqrt(60.0) if sigma_1m > 0 else 0.0
        sigma_used = max(sigma_1m, cfg.sigma_floor)

        lookback_prices = price_history[-6:]
        lookback_ts = ts_history[-6:]
        dd_bb = compute_drawdown_bounce(lookback_prices)
        slope_b = regression_slope_per_minute(lookback_ts, lookback_prices, window_seconds=300)

        m = minutes_remaining(epoch_end, now_ts=ts)
        m_eff = max(m, 0.25)

        p_fair_up = win_probability(
            p_now=p_now,
            strike=strike,
            mu=0.0,
            m_eff=m_eff,
            sigma_used=max(sigma_used, cfg.sigma_floor),
        )

        spread_base = _clamp(0.006 + (18.0 * sigma_used) + (0.004 if m < 1.0 else 0.0), 0.004, 0.05)
        mid_up = _clamp(p_fair_up, 0.01 + spread_base / 2.0, 0.99 - spread_base / 2.0)
        mid_down = _clamp(1.0 - mid_up, 0.01 + spread_base / 2.0, 0.99 - spread_base / 2.0)

        liquidity_factor = 1.0 + 0.5 * abs(math.sin(ts / 1800.0))
        ob_up = _synthetic_orderbook(mid=mid_up, spread_value=spread_base, trade_size=cfg.trade_size, liq=liquidity_factor)
        ob_down = _synthetic_orderbook(mid=mid_down, spread_value=spread_base, trade_size=cfg.trade_size, liq=liquidity_factor)

        spread_up = spread(ob_up)
        spread_down = spread(ob_down)
        q_exec_up = q_exec(ob_up, size=cfg.trade_size, side="buy")
        q_exec_down = q_exec(ob_down, size=cfg.trade_size, side="buy")
        slippage_up = estimate_slippage(ob_up, size=cfg.trade_size, side="buy")
        slippage_down = estimate_slippage(ob_down, size=cfg.trade_size, side="buy")

        outcome = evaluate_entry(
            DecisionInputs(
                strike=strike,
                p_now=p_now,
                m=m,
                sigma_used=sigma_used,
                sigma_floor=cfg.sigma_floor,
                k=cfg.k_vol_buffer,
                delta_oracle=cfg.delta_oracle,
                slope_b=slope_b,
                drawdown_from_high_5m=dd_bb.drawdown_from_high_5m,
                bounce_from_low_5m=dd_bb.bounce_from_low_5m,
                dd_th=cfg.drawdown_threshold,
                bb_th=cfg.bounce_threshold,
                spread_up=spread_up,
                spread_down=spread_down,
                q_exec_up=q_exec_up,
                q_exec_down=q_exec_down,
                est_slippage_up=slippage_up,
                est_slippage_down=slippage_down,
                est_taker_fee=cfg.est_taker_fee,
                est_maker_friction=cfg.est_maker_friction,
                c_floor=cfg.c_floor,
                m0=cfg.m0,
            )
        )

        row = _build_epoch_row(
            ts=ts,
            epoch_start=epoch_start,
            epoch_end=epoch_end,
            strike=strike,
            p_now=p_now,
            sigma_1s=sigma_1s,
            sigma_1m=sigma_1m,
            sigma_used=sigma_used,
            cfg=cfg,
            m=m,
            m_eff=m_eff,
            dd=dd_bb.drawdown_from_high_5m,
            bb=dd_bb.bounce_from_low_5m,
            slope_b=slope_b,
            spread_up=spread_up,
            spread_down=spread_down,
            q_exec_up=q_exec_up,
            q_exec_down=q_exec_down,
            slippage_up=slippage_up,
            slippage_down=slippage_down,
            outcome=outcome,
            execution_actions=_simulate_actions(outcome=outcome, spread_up=spread_up, spread_down=spread_down),
        )
        rows.append(row)

    return rows


def rolling_sigma_1m(prices: list[float], window: int = 60) -> float:
    if len(prices) < 3:
        return 0.0

    segment = prices[-(window + 1) :]
    rets: list[float] = []
    for i in range(1, len(segment)):
        prev = segment[i - 1]
        cur = segment[i]
        if prev <= 0 or cur <= 0:
            continue
        rets.append(math.log(cur / prev))

    if len(rets) < 2:
        return 0.0
    return float(statistics.pstdev(rets))


def _synthetic_orderbook(*, mid: float, spread_value: float, trade_size: float, liq: float) -> OrderBookSnapshot:
    tick = 0.001
    half = spread_value / 2.0

    best_bid = _clamp(mid - half, 0.001, 0.999)
    best_ask = _clamp(mid + half, best_bid + tick, 0.999)

    size_base = max(trade_size * 1.5 * liq, trade_size + 1.0)
    asks = [
        OrderLevel(price=best_ask, size=size_base * 0.7),
        OrderLevel(price=_clamp(best_ask + tick, 0.001, 0.999), size=size_base * 0.9),
        OrderLevel(price=_clamp(best_ask + 2 * tick, 0.001, 0.999), size=size_base * 1.2),
    ]
    bids = [
        OrderLevel(price=best_bid, size=size_base * 0.7),
        OrderLevel(price=_clamp(best_bid - tick, 0.001, 0.999), size=size_base * 0.9),
        OrderLevel(price=_clamp(best_bid - 2 * tick, 0.001, 0.999), size=size_base * 1.2),
    ]

    bids = sorted(bids, key=lambda x: x.price, reverse=True)
    asks = sorted(asks, key=lambda x: x.price)
    return OrderBookSnapshot(bids=bids, asks=asks)


def _simulate_actions(*, outcome: DecisionOutcome, spread_up: float, spread_down: float) -> list[dict[str, Any]]:
    actions: list[dict[str, Any]] = []
    if not outcome.action.startswith("ENTER_") or outcome.costs is None:
        return actions

    actions.append({"action": "place"})
    spread_used = spread_up if outcome.direction == "UP" else spread_down
    fill_threshold = max(0.0015, 0.25 * spread_used)
    headroom = outcome.costs.limit_max - outcome.q_exec
    if math.isfinite(headroom) and headroom > fill_threshold:
        actions.append({"action": "fill"})
    return actions


def _build_epoch_row(
    *,
    ts: int,
    epoch_start: int,
    epoch_end: int,
    strike: float,
    p_now: float,
    sigma_1s: float,
    sigma_1m: float,
    sigma_used: float,
    cfg: BotConfig,
    m: float,
    m_eff: float,
    dd: float,
    bb: float,
    slope_b: float,
    spread_up: float,
    spread_down: float,
    q_exec_up: float,
    q_exec_down: float,
    slippage_up: float,
    slippage_down: float,
    outcome: DecisionOutcome,
    execution_actions: list[dict[str, Any]],
) -> dict[str, Any]:
    direction = outcome.direction
    spread_dir = spread_up if direction == "UP" else spread_down
    q_exec_dir = q_exec_up if direction == "UP" else q_exec_down
    slippage_dir = slippage_up if direction == "UP" else slippage_down

    costs = outcome.costs
    return {
        "event_type": "epoch",
        "timestamps": ts,
        "discovered_slug": f"btc-updown-15m-{epoch_end}",
        "conditionId": f"backtest-{epoch_end}",
        "tokenIds": {"UP": f"up-{epoch_end}", "DOWN": f"down-{epoch_end}"},
        "epoch_start": epoch_start,
        "epoch_end": epoch_end,
        "strike": strike,
        "P_now": p_now,
        "sigma_1s": sigma_1s,
        "sigma_1m": sigma_1m,
        "sigma_used": sigma_used,
        "sigma_floor": cfg.sigma_floor,
        "m": m,
        "m_eff": m_eff,
        "Buffer_vol": outcome.buffer_vol,
        "Buffer": outcome.buffer,
        "delta_oracle": cfg.delta_oracle,
        "drawdown_from_high_5m": dd,
        "bounce_from_low_5m": bb,
        "b": slope_b,
        "mu": outcome.drift.mu,
        "mu_cap": outcome.drift.mu_cap,
        "p_win_up": outcome.p_win_up,
        "p_win": outcome.p_win_directional,
        "spread_up": spread_up,
        "spread_down": spread_down,
        "q_exec_up": q_exec_up,
        "q_exec_down": q_exec_down,
        "est_slippage_up": slippage_up,
        "est_slippage_down": slippage_down,
        "Spread": spread_dir,
        "Q_exec_size": q_exec_dir,
        "Est_Slippage": slippage_dir,
        "Est_Taker_Fee": cfg.est_taker_fee,
        "Est_Maker_Friction": cfg.est_maker_friction,
        "c_floor": cfg.c_floor,
        "c_dynamic": costs.c_dynamic if costs is not None else None,
        "c_final": costs.c_final if costs is not None else None,
        "m0": cfg.m0,
        "Limit_max": costs.limit_max if costs is not None else None,
        "decision": outcome.action,
        "decision_reason": outcome.reason,
        "execution_actions": execution_actions,
        "execution_state": "BACKTEST",
        "orderbook_source": "synthetic_backtest",
        "proxy_source": "binance_1m_close",
    }


def _clamp(x: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, x))


def main() -> None:
    args = parse_args()
    summary = run_backtest(hours=args.hours, output_path=args.output_path, timeout_s=args.timeout_s)

    out: dict[str, Any] = {"backtest": summary}

    if args.run_calibration:
        from .orchestrator import run_calibration

        spec = CalibrationSpec(
            window_hours=args.hours,
            objective=args.objective,
            enter_low=args.enter_low,
            enter_high=args.enter_high,
            scope=args.scope,
            seed=args.seed,
            workers=args.workers,
            candidates=args.candidates,
            top_k_per_worker=args.top_k_per_worker,
        )
        result = run_calibration(spec, log_path=args.output_path, output_dir=args.calibration_output)
        out["calibration"] = {
            "run_id": result.get("run_id"),
            "run_dir": result.get("run_dir"),
            "no_feasible_candidates": result.get("no_feasible_candidates"),
        }

    print(json.dumps(out, ensure_ascii=False))


if __name__ == "__main__":
    main()
