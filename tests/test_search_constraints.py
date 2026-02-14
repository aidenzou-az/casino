from __future__ import annotations

from src.calibration.search import check_hard_constraints
from src.calibration.types import CalibrationSpec, ReplayMetrics


def _metrics(**overrides) -> ReplayMetrics:
    base = ReplayMetrics(
        ticks=100,
        enter_count=15,
        fill_count=5,
        cancel_count=0,
        replace_count=0,
        safe_mode_count=0,
        unit_error_count=0,
        enter_rate=0.15,
        avg_limit_headroom=0.01,
        blocker_ratio=0.2,
        q_exec_finite_rate=1.0,
        decision_counts={"ENTER_UP": 15},
        blocker_reason_counts={},
        double_open_incident=0,
        atomic_replace_violation=0,
    )
    return ReplayMetrics(**{**base.__dict__, **overrides})


def test_constraint_rejects_enter_rate_out_of_range() -> None:
    spec = CalibrationSpec(enter_low=0.10, enter_high=0.20)
    feasible, reason = check_hard_constraints(_metrics(enter_rate=0.25), spec)
    assert feasible is False
    assert reason == "ENTER_RATE_OUT_OF_RANGE"


def test_constraint_rejects_unit_errors_and_low_finite_rate() -> None:
    spec = CalibrationSpec(enter_low=0.10, enter_high=0.20)

    feasible, reason = check_hard_constraints(_metrics(unit_error_count=1), spec)
    assert feasible is False
    assert reason == "UNIT_ERROR_NON_ZERO"

    feasible, reason = check_hard_constraints(_metrics(q_exec_finite_rate=0.8), spec)
    assert feasible is False
    assert reason == "Q_EXEC_FINITE_RATE_LOW"
