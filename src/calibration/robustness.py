from __future__ import annotations

import math
import statistics
from dataclasses import asdict

from .replay import replay_with_params
from .search import check_hard_constraints
from .types import CalibrationSpec, CandidateScore, ReplayMetrics, ReplayTick, RobustScore, WalkforwardFold


def build_walkforward_folds(ticks: list[ReplayTick]) -> list[WalkforwardFold]:
    if not ticks:
        return []

    ts_min = min(t.ts for t in ticks)

    hour = 3600
    plan = [
        ("fold1", 0 * hour, 36 * hour, 36 * hour, 48 * hour),
        ("fold2", 12 * hour, 48 * hour, 48 * hour, 60 * hour),
        ("fold3", 24 * hour, 60 * hour, 60 * hour, 72 * hour),
    ]

    folds: list[WalkforwardFold] = []
    for name, tr_s, tr_e, va_s, va_e in plan:
        fold = WalkforwardFold(
            name=name,
            train_start_ts=ts_min + tr_s,
            train_end_ts=ts_min + tr_e,
            val_start_ts=ts_min + va_s,
            val_end_ts=ts_min + va_e,
        )
        folds.append(fold)
    return folds


def evaluate_robustness(
    candidates: list[CandidateScore],
    ticks: list[ReplayTick],
    spec: CalibrationSpec,
) -> list[RobustScore]:
    folds = build_walkforward_folds(ticks)
    out: list[RobustScore] = []
    for candidate in candidates:
        out.append(_score_candidate(candidate, ticks=ticks, folds=folds, spec=spec))

    out.sort(key=lambda x: x.robust_score, reverse=True)
    return out


def robust_scores_to_json(scores: list[RobustScore]) -> list[dict]:
    rows: list[dict] = []
    for score in scores:
        row = asdict(score)
        rows.append(row)
    return rows


def _score_candidate(
    candidate: CandidateScore,
    *,
    ticks: list[ReplayTick],
    folds: list[WalkforwardFold],
    spec: CalibrationSpec,
) -> RobustScore:
    fold_metrics: list[ReplayMetrics] = []
    for fold in folds:
        val_ticks = _slice_ticks(ticks, fold.val_start_ts, fold.val_end_ts)
        if not val_ticks:
            continue
        metrics, _ = replay_with_params(val_ticks, candidate.params)
        fold_metrics.append(metrics)

    if not fold_metrics:
        # Fallback to overall validation metrics if folds are empty.
        fold_metrics = [candidate.validate_metrics]

    fill_values = [float(m.fill_count) for m in fold_metrics]
    enter_values = [float(m.enter_rate) for m in fold_metrics]

    mean_fill = statistics.fmean(fill_values) if fill_values else 0.0
    std_fill = statistics.pstdev(fill_values) if len(fill_values) >= 2 else 0.0
    mean_enter = statistics.fmean(enter_values) if enter_values else 0.0
    std_enter = statistics.pstdev(enter_values) if len(enter_values) >= 2 else 0.0

    stress_penalty = _stress_penalty(ticks=ticks, params=candidate.params, spec=spec)

    target = (spec.enter_low + spec.enter_high) / 2.0
    score = mean_fill
    score -= 20.0 * abs(mean_enter - target)
    score -= 5.0 * std_fill
    score -= 50.0 * std_enter
    score -= stress_penalty

    return RobustScore(
        params=candidate.params,
        robust_score=score,
        mean_fill_count=mean_fill,
        std_fill_count=std_fill,
        mean_enter_rate=mean_enter,
        std_enter_rate=std_enter,
        stress_penalty=stress_penalty,
        fold_metrics=fold_metrics,
    )


def _stress_penalty(*, ticks: list[ReplayTick], params, spec: CalibrationSpec) -> float:
    if not ticks:
        return 0.0

    sigmas = sorted(t.sigma_used for t in ticks)
    sigma_q90 = _quantile(sigmas, 0.90)

    high_vol = [t for t in ticks if t.sigma_used >= sigma_q90]
    near_close = [t for t in ticks if t.m <= 1.0]
    low_depth = [t for t in ticks if (not math.isfinite(t.q_exec_up)) or (not math.isfinite(t.q_exec_down))]

    penalty = 0.0
    for subset in (high_vol, near_close, low_depth):
        if not subset:
            continue
        metrics, _ = replay_with_params(subset, params)
        feasible, _ = check_hard_constraints(metrics, spec)
        if not feasible:
            penalty += 15.0
        if metrics.unit_error_count > 0:
            penalty += 20.0

    return penalty


def _slice_ticks(ticks: list[ReplayTick], start_ts: int, end_ts: int) -> list[ReplayTick]:
    return [t for t in ticks if start_ts <= t.ts < end_ts]


def _quantile(values: list[float], q: float) -> float:
    if not values:
        return 0.0
    idx = int(round((len(values) - 1) * max(0.0, min(1.0, q))))
    return values[idx]
