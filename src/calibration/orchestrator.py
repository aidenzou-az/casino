from __future__ import annotations

import argparse
import json
import math
import time
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from ..config import BotConfig
from .replay import parse_replay_tick, parity_summary
from .report import build_slack_summary, candidate_to_json, robust_to_json, write_env_file, write_json, write_markdown_report
from .robustness import evaluate_robustness
from .search import evaluate_candidate, run_parallel_search
from .types import CalibrationSpec, CandidateScore, ParamSet, ReplayTick


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Offline calibration orchestrator for BTC 15m bot")
    parser.add_argument("--window-hours", type=int, default=72)
    parser.add_argument("--objective", type=str, default="fills")
    parser.add_argument("--enter-low", type=float, default=0.10)
    parser.add_argument("--enter-high", type=float, default=0.20)
    parser.add_argument("--scope", type=str, default="full", choices=["full", "buffer_only", "buffer_exec"])
    parser.add_argument("--workers", type=int, default=4)
    parser.add_argument("--seed", type=int, default=7)
    parser.add_argument("--candidates", type=int, default=1200)
    parser.add_argument("--top-k-per-worker", type=int, default=30)
    parser.add_argument("--log-path", type=Path, default=Path("logs/bot.jsonl"))
    parser.add_argument("--output-dir", type=Path, default=Path("logs/calibration"))
    return parser.parse_args()


def run_calibration(spec: CalibrationSpec, *, log_path: Path, output_dir: Path) -> dict[str, Any]:
    raw_rows = _load_epoch_rows(log_path)
    if not raw_rows:
        raise RuntimeError(f"No epoch rows found in {log_path}")

    run_id = datetime.now(UTC).strftime("run_%Y%m%dT%H%M%SZ")
    run_dir = output_dir / run_id
    run_dir.mkdir(parents=True, exist_ok=True)

    rows_window = _apply_time_window(raw_rows, hours=spec.window_hours)
    qa_report, ticks = _qa_and_parse(rows_window)

    downgraded_window = False
    if spec.window_hours >= 72 and _insufficient_two_day_cycles(ticks):
        downgraded_window = True
        rows_window = _apply_time_window(raw_rows, hours=48)
        qa_report, ticks = _qa_and_parse(rows_window)

    if not ticks:
        raise RuntimeError("No valid replay ticks after QA")

    qa_report["window_hours_requested"] = spec.window_hours
    qa_report["window_hours_used"] = 48 if downgraded_window else spec.window_hours
    qa_report["downgraded_to_48h"] = downgraded_window

    clean_parquet = run_dir / "clean_ticks.parquet"
    _write_clean_ticks_parquet(ticks, clean_parquet)
    write_json(run_dir / "qa_report.json", qa_report)

    cfg = BotConfig.from_env()
    baseline_params = _build_baseline_params(cfg=cfg, rows=rows_window)

    parity = parity_summary(ticks, baseline_params)
    write_json(run_dir / "baseline_replay.json", parity["replay"])
    write_json(run_dir / "parity_diff.json", parity["parity_diff"])

    train_ticks, validate_ticks = _split_train_validate(ticks)
    baseline_score = evaluate_candidate(baseline_params, train_ticks, validate_ticks, spec)

    search_result = run_parallel_search(train_ticks, validate_ticks, spec)

    for idx, shard_scores in enumerate(search_result.shard_top_candidates):
        shard_path = run_dir / f"candidates_shard_{idx}.jsonl"
        with shard_path.open("w", encoding="utf-8") as f:
            for score in shard_scores:
                f.write(json.dumps(candidate_to_json(score), sort_keys=True) + "\n")

    write_json(run_dir / "rejected_candidates.json", search_result.rejected_reason_counts)

    candidate_pool: list[CandidateScore] = []
    if search_result.top_candidates:
        candidate_pool.extend(search_result.top_candidates[:50])
    candidate_pool.append(baseline_score)

    robust_scores = evaluate_robustness(candidate_pool, ticks=ticks, spec=spec)
    write_json(run_dir / "robust_scores.json", [robust_to_json(s) for s in robust_scores])

    selected_score = baseline_score
    selected_robust = None
    feasible_pool = [c for c in candidate_pool if c.feasible]
    no_feasible_candidates = not feasible_pool
    if feasible_pool:
        feasible_robust = evaluate_robustness(feasible_pool, ticks=ticks, spec=spec)
        if feasible_robust:
            selected_robust = feasible_robust[0]
            maybe = _find_candidate_by_params(feasible_pool, selected_robust.params)
            if maybe is not None:
                selected_score = maybe
    elif robust_scores:
        # No feasible candidate found under hard constraints; fail closed to baseline.
        selected_robust = robust_scores[0]

    write_env_file(run_dir / "recommended.env", selected_score.params, header="recommended parameters")
    write_env_file(run_dir / "rollback.env", baseline_score.params, header="baseline rollback parameters")

    write_markdown_report(
        run_dir / "calibration_report.md",
        spec=spec,
        qa_report=qa_report,
        baseline=baseline_score,
        selected=selected_score,
        selected_robust=selected_robust,
        downgraded_window=downgraded_window,
        no_feasible_candidates=no_feasible_candidates,
    )
    (run_dir / "slack_summary.txt").write_text(
        build_slack_summary(
            spec=spec,
            baseline=baseline_score,
            selected=selected_score,
            downgraded_window=downgraded_window,
            no_feasible_candidates=no_feasible_candidates,
        )
        + "\n"
    )

    final_payload = {
        "run_id": run_id,
        "run_dir": str(run_dir),
        "generated_at": int(time.time()),
        "spec": asdict(spec),
        "qa_report": qa_report,
        "no_feasible_candidates": no_feasible_candidates,
        "baseline": candidate_to_json(baseline_score),
        "selected": candidate_to_json(selected_score),
        "selected_robust": robust_to_json(selected_robust) if selected_robust is not None else None,
        "parity_diff": parity["parity_diff"],
        "artifacts": {
            "clean_ticks_parquet": str(clean_parquet),
            "qa_report": str(run_dir / "qa_report.json"),
            "baseline_replay": str(run_dir / "baseline_replay.json"),
            "parity_diff": str(run_dir / "parity_diff.json"),
            "rejected_candidates": str(run_dir / "rejected_candidates.json"),
            "robust_scores": str(run_dir / "robust_scores.json"),
            "recommended_env": str(run_dir / "recommended.env"),
            "rollback_env": str(run_dir / "rollback.env"),
            "calibration_report": str(run_dir / "calibration_report.md"),
            "slack_summary": str(run_dir / "slack_summary.txt"),
        },
    }

    write_json(run_dir / "final_selection.json", final_payload)
    return final_payload


def main() -> None:
    args = parse_args()
    spec = CalibrationSpec(
        window_hours=args.window_hours,
        objective=args.objective,
        enter_low=args.enter_low,
        enter_high=args.enter_high,
        scope=args.scope,
        seed=args.seed,
        workers=args.workers,
        candidates=args.candidates,
        top_k_per_worker=args.top_k_per_worker,
    )
    result = run_calibration(spec, log_path=args.log_path, output_dir=args.output_dir)
    print(json.dumps({"run_id": result["run_id"], "run_dir": result["run_dir"]}, ensure_ascii=False))


def _load_epoch_rows(path: Path) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    if not path.exists():
        return rows

    for line in path.read_text().splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            row = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(row, dict):
            continue
        if row.get("event_type") != "epoch":
            continue
        rows.append(row)

    rows.sort(key=lambda x: int(x.get("timestamps") or 0))
    return rows


def _apply_time_window(rows: list[dict[str, Any]], *, hours: int) -> list[dict[str, Any]]:
    if not rows:
        return []
    max_ts = max(int(r.get("timestamps") or 0) for r in rows)
    threshold = max_ts - max(1, hours) * 3600
    return [r for r in rows if int(r.get("timestamps") or 0) >= threshold]


def _qa_and_parse(rows: list[dict[str, Any]]) -> tuple[dict[str, Any], list[ReplayTick]]:
    deduped: list[dict[str, Any]] = []
    seen: set[tuple[int, str]] = set()

    duplicate_rows = 0
    for row in rows:
        ts = int(row.get("timestamps") or 0)
        slug = str(row.get("discovered_slug") or "")
        key = (ts, slug)
        if key in seen:
            duplicate_rows += 1
            continue
        seen.add(key)
        deduped.append(row)

    dropped_missing = 0
    dropped_non_finite = 0
    dropped_unit_error = 0

    ticks: list[ReplayTick] = []
    for row in deduped:
        reason = str(row.get("decision_reason") or "")
        if reason.startswith("UNIT_ERROR:"):
            dropped_unit_error += 1
            continue

        tick = parse_replay_tick(row)
        if tick is None:
            dropped_missing += 1
            continue

        if not _core_tick_is_finite(tick):
            dropped_non_finite += 1
            continue

        ticks.append(tick)

    ticks.sort(key=lambda t: t.ts)

    utc_days = sorted({datetime.fromtimestamp(t.ts, tz=UTC).strftime("%Y-%m-%d") for t in ticks})

    qa_report = {
        "raw_rows": len(rows),
        "deduped_rows": len(deduped),
        "duplicate_rows": duplicate_rows,
        "dropped_missing_required": dropped_missing,
        "dropped_non_finite": dropped_non_finite,
        "dropped_unit_error": dropped_unit_error,
        "valid_ticks": len(ticks),
        "utc_days": utc_days,
        "utc_day_count": len(utc_days),
        "first_ts": ticks[0].ts if ticks else None,
        "last_ts": ticks[-1].ts if ticks else None,
    }
    return qa_report, ticks


def _core_tick_is_finite(tick: ReplayTick) -> bool:
    core = (
        tick.strike,
        tick.p_now,
        tick.m,
        tick.sigma_used,
        tick.slope_b,
        tick.drawdown_from_high_5m,
        tick.bounce_from_low_5m,
    )
    if not all(math.isfinite(x) for x in core):
        return False

    probability_fields = (
        tick.spread_up,
        tick.spread_down,
        tick.est_slippage_up,
        tick.est_slippage_down,
    )
    for value in probability_fields:
        if not math.isfinite(value):
            return False
        if value < 0.0 or value > 1.0:
            return False

    for value in (tick.q_exec_up, tick.q_exec_down):
        if math.isfinite(value) and (value < 0.0 or value > 1.0):
            return False

    return True


def _insufficient_two_day_cycles(ticks: list[ReplayTick]) -> bool:
    days = {datetime.fromtimestamp(t.ts, tz=UTC).strftime("%Y-%m-%d") for t in ticks}
    return len(days) < 2


def _split_train_validate(ticks: list[ReplayTick]) -> tuple[list[ReplayTick], list[ReplayTick]]:
    if not ticks:
        return [], []
    max_ts = ticks[-1].ts
    split_ts = max_ts - (24 * 3600)

    train = [t for t in ticks if t.ts < split_ts]
    validate = [t for t in ticks if t.ts >= split_ts]

    if train and validate:
        return train, validate

    split_idx = max(1, int(len(ticks) * 0.7))
    return ticks[:split_idx], ticks[split_idx:]


def _build_baseline_params(cfg: BotConfig, rows: list[dict[str, Any]]) -> ParamSet:
    latest = rows[-1] if rows else {}

    def pick_float(key: str, default: float) -> float:
        val = latest.get(key)
        if val is None:
            return default
        try:
            out = float(val)
        except (TypeError, ValueError):
            return default
        return out if math.isfinite(out) else default

    params = ParamSet(
        delta_oracle=pick_float("delta_oracle", cfg.delta_oracle),
        k_vol_buffer=cfg.k_vol_buffer,
        sigma_floor=pick_float("sigma_floor", cfg.sigma_floor),
        drawdown_threshold=cfg.drawdown_threshold,
        bounce_threshold=cfg.bounce_threshold,
        drift_suppress_factor=cfg.drift_suppress_factor,
        c_floor=pick_float("c_floor", cfg.c_floor),
        m0=pick_float("m0", cfg.m0),
        est_maker_friction=pick_float("Est_Maker_Friction", cfg.est_maker_friction),
        est_taker_fee=pick_float("Est_Taker_Fee", cfg.est_taker_fee),
        trade_size=cfg.trade_size,
        toxic_floor=cfg.toxic_floor,
        toxic_cap=cfg.toxic_cap,
    )
    if params.toxic_cap < params.toxic_floor + 10.0:
        params = ParamSet(**{**asdict(params), "toxic_cap": params.toxic_floor + 10.0})
    return params


def _find_candidate_by_params(candidates: list[CandidateScore], params: ParamSet) -> CandidateScore | None:
    for candidate in candidates:
        if candidate.params == params:
            return candidate
    return None


def _write_clean_ticks_parquet(ticks: list[ReplayTick], parquet_path: Path) -> None:
    parquet_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_jsonl = parquet_path.with_suffix(".jsonl")

    with tmp_jsonl.open("w", encoding="utf-8") as f:
        for tick in ticks:
            f.write(json.dumps(asdict(tick), sort_keys=True) + "\n")

    try:
        import duckdb

        con = duckdb.connect()
        con.execute("CREATE OR REPLACE TABLE clean_ticks AS SELECT * FROM read_json_auto(?)", [str(tmp_jsonl)])
        con.execute("COPY clean_ticks TO ? (FORMAT PARQUET)", [str(parquet_path)])
        con.close()
    except Exception:
        # Fail soft: keep a text fallback with requested filename for downstream visibility.
        parquet_path.write_text(tmp_jsonl.read_text())
    finally:
        try:
            tmp_jsonl.unlink()
        except OSError:
            pass


if __name__ == "__main__":
    main()
