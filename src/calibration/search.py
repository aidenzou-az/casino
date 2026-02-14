from __future__ import annotations

import random
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from dataclasses import asdict, dataclass
from typing import Any

from .replay import replay_with_params
from .types import CalibrationSpec, CandidateScore, ParamSet, ReplayMetrics, ReplayTick


@dataclass(frozen=True)
class SearchResult:
    top_candidates: list[CandidateScore]
    shard_top_candidates: list[list[CandidateScore]]
    rejected_reason_counts: dict[str, int]


def random_param_set(rng: random.Random, *, scope: str = "full") -> ParamSet:
    base = ParamSet(
        delta_oracle=rng.uniform(2.0, 120.0),
        k_vol_buffer=rng.uniform(0.2, 4.0),
        sigma_floor=rng.uniform(5e-5, 2e-3),
        drawdown_threshold=rng.uniform(20.0, 250.0),
        bounce_threshold=rng.uniform(20.0, 250.0),
        drift_suppress_factor=rng.uniform(0.0, 0.8),
        c_floor=rng.uniform(0.005, 0.08),
        m0=rng.uniform(0.001, 0.05),
        est_maker_friction=rng.uniform(0.0005, 0.02),
        est_taker_fee=rng.uniform(0.0, 0.02),
        trade_size=rng.uniform(2.0, 20.0),
        toxic_floor=rng.uniform(5.0, 80.0),
        toxic_cap=rng.uniform(40.0, 220.0),
    )
    if base.toxic_cap < (base.toxic_floor + 10.0):
        base = ParamSet(**{**asdict(base), "toxic_cap": base.toxic_floor + 10.0})

    if scope == "full":
        return base

    if scope == "buffer_only":
        return ParamSet(
            delta_oracle=base.delta_oracle,
            k_vol_buffer=base.k_vol_buffer,
            sigma_floor=base.sigma_floor,
            drawdown_threshold=50.0,
            bounce_threshold=50.0,
            drift_suppress_factor=0.3,
            c_floor=0.02,
            m0=0.01,
            est_maker_friction=0.003,
            est_taker_fee=0.0,
            trade_size=10.0,
            toxic_floor=20.0,
            toxic_cap=120.0,
        )

    if scope == "buffer_exec":
        return ParamSet(
            delta_oracle=base.delta_oracle,
            k_vol_buffer=base.k_vol_buffer,
            sigma_floor=base.sigma_floor,
            drawdown_threshold=50.0,
            bounce_threshold=50.0,
            drift_suppress_factor=0.3,
            c_floor=0.02,
            m0=base.m0,
            est_maker_friction=0.003,
            est_taker_fee=0.0,
            trade_size=base.trade_size,
            toxic_floor=20.0,
            toxic_cap=120.0,
        )

    return base


def rank_tuple_for_metrics(metrics: ReplayMetrics, *, enter_low: float, enter_high: float) -> tuple[float, float, float, float, float]:
    target = (enter_low + enter_high) / 2.0
    return (
        -float(metrics.fill_count),
        abs(metrics.enter_rate - target),
        -metrics.avg_limit_headroom,
        metrics.blocker_ratio,
        float(metrics.safe_mode_count),
    )


def evaluate_candidate(
    params: ParamSet,
    train_ticks: list[ReplayTick],
    validate_ticks: list[ReplayTick],
    spec: CalibrationSpec,
) -> CandidateScore:
    train_metrics, _ = replay_with_params(train_ticks, params)
    validate_metrics, _ = replay_with_params(validate_ticks, params)

    feasible, reason = _check_hard_constraints(validate_metrics, spec)
    rank_tuple = rank_tuple_for_metrics(validate_metrics, enter_low=spec.enter_low, enter_high=spec.enter_high)
    return CandidateScore(
        params=params,
        train_metrics=train_metrics,
        validate_metrics=validate_metrics,
        feasible=feasible,
        reject_reason=reason,
        rank_tuple=rank_tuple,
    )


def check_hard_constraints(metrics: ReplayMetrics, spec: CalibrationSpec) -> tuple[bool, str | None]:
    return _check_hard_constraints(metrics, spec)


def run_parallel_search(
    train_ticks: list[ReplayTick],
    validate_ticks: list[ReplayTick],
    spec: CalibrationSpec,
) -> SearchResult:
    rng = random.Random(spec.seed)
    candidates = [random_param_set(rng, scope=spec.scope) for _ in range(max(1, spec.candidates))]

    worker_count = max(1, spec.workers)
    shards: list[list[ParamSet]] = [[] for _ in range(worker_count)]
    for idx, params in enumerate(candidates):
        shards[idx % worker_count].append(params)

    args: list[tuple[int, list[ParamSet], list[ReplayTick], list[ReplayTick], CalibrationSpec]] = []
    for shard_idx, shard in enumerate(shards):
        args.append((shard_idx, shard, train_ticks, validate_ticks, spec))

    shard_results: list[dict[str, Any]]
    if worker_count == 1:
        shard_results = [_worker_search(args[0])]
    else:
        with ProcessPoolExecutor(max_workers=worker_count) as pool:
            shard_results = list(pool.map(_worker_search, args))

    rejected: Counter[str] = Counter()
    shard_top: list[list[CandidateScore]] = []
    global_top: list[CandidateScore] = []

    for result in sorted(shard_results, key=lambda x: int(x["shard_idx"])):
        for reason, n in result["rejected_reason_counts"].items():
            rejected[reason] += int(n)

        shard_scores = [_decode_candidate_score(x) for x in result["top_candidates"]]
        shard_top.append(shard_scores)
        global_top.extend(shard_scores)

    global_top.sort(key=lambda c: (0 if c.feasible else 1, c.rank_tuple))
    keep_n = max(spec.top_k_per_worker * max(1, spec.workers), 1)

    return SearchResult(
        top_candidates=global_top[:keep_n],
        shard_top_candidates=shard_top,
        rejected_reason_counts=dict(rejected),
    )


def _worker_search(
    arg: tuple[int, list[ParamSet], list[ReplayTick], list[ReplayTick], CalibrationSpec]
) -> dict[str, Any]:
    shard_idx, params_list, train_ticks, validate_ticks, spec = arg
    rejected: Counter[str] = Counter()
    feasible_scores: list[CandidateScore] = []
    all_scores: list[CandidateScore] = []

    for params in params_list:
        score = evaluate_candidate(params, train_ticks, validate_ticks, spec)
        all_scores.append(score)
        if score.feasible:
            feasible_scores.append(score)
        else:
            rejected[score.reject_reason or "UNKNOWN"] += 1

    top_n = max(1, spec.top_k_per_worker)
    if feasible_scores:
        feasible_scores.sort(key=lambda c: c.rank_tuple)
        top = feasible_scores[:top_n]
    else:
        all_scores.sort(key=lambda c: c.rank_tuple)
        top = all_scores[:top_n]

    return {
        "shard_idx": shard_idx,
        "top_candidates": [_encode_candidate_score(s) for s in top],
        "rejected_reason_counts": dict(rejected),
    }


def _check_hard_constraints(metrics: ReplayMetrics, spec: CalibrationSpec) -> tuple[bool, str | None]:
    if metrics.unit_error_count != 0:
        return False, "UNIT_ERROR_NON_ZERO"

    if metrics.enter_rate < spec.enter_low or metrics.enter_rate > spec.enter_high:
        return False, "ENTER_RATE_OUT_OF_RANGE"

    if metrics.double_open_incident != 0:
        return False, "DOUBLE_OPEN_INCIDENT"

    if metrics.atomic_replace_violation != 0:
        return False, "ATOMIC_REPLACE_VIOLATION"

    if metrics.q_exec_finite_rate < 0.99:
        return False, "Q_EXEC_FINITE_RATE_LOW"

    return True, None


def _encode_candidate_score(score: CandidateScore) -> dict[str, Any]:
    return {
        "params": asdict(score.params),
        "train_metrics": asdict(score.train_metrics),
        "validate_metrics": asdict(score.validate_metrics),
        "feasible": score.feasible,
        "reject_reason": score.reject_reason,
        "rank_tuple": list(score.rank_tuple),
    }


def _decode_candidate_score(raw: dict[str, Any]) -> CandidateScore:
    return CandidateScore(
        params=ParamSet(**raw["params"]),
        train_metrics=ReplayMetrics(**raw["train_metrics"]),
        validate_metrics=ReplayMetrics(**raw["validate_metrics"]),
        feasible=bool(raw["feasible"]),
        reject_reason=raw.get("reject_reason"),
        rank_tuple=tuple(float(x) for x in raw.get("rank_tuple", [])),
    )
