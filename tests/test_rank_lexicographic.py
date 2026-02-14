from __future__ import annotations

from src.calibration.search import rank_tuple_for_metrics
from src.calibration.types import ReplayMetrics


def _metrics(*, fills: int, enter_rate: float, headroom: float, blocker_ratio: float, safe_modes: int) -> ReplayMetrics:
    return ReplayMetrics(
        ticks=100,
        enter_count=20,
        fill_count=fills,
        cancel_count=0,
        replace_count=0,
        safe_mode_count=safe_modes,
        unit_error_count=0,
        enter_rate=enter_rate,
        avg_limit_headroom=headroom,
        blocker_ratio=blocker_ratio,
        q_exec_finite_rate=1.0,
        decision_counts={},
        blocker_reason_counts={},
        double_open_incident=0,
        atomic_replace_violation=0,
    )


def test_lexicographic_rank_prefers_more_fills_first() -> None:
    a = _metrics(fills=10, enter_rate=0.15, headroom=0.01, blocker_ratio=0.3, safe_modes=0)
    b = _metrics(fills=8, enter_rate=0.15, headroom=0.02, blocker_ratio=0.1, safe_modes=0)

    rank_a = rank_tuple_for_metrics(a, enter_low=0.10, enter_high=0.20)
    rank_b = rank_tuple_for_metrics(b, enter_low=0.10, enter_high=0.20)
    assert rank_a < rank_b


def test_lexicographic_rank_uses_enter_distance_after_fill_tie() -> None:
    a = _metrics(fills=5, enter_rate=0.15, headroom=0.005, blocker_ratio=0.3, safe_modes=1)
    b = _metrics(fills=5, enter_rate=0.19, headroom=0.02, blocker_ratio=0.1, safe_modes=0)

    rank_a = rank_tuple_for_metrics(a, enter_low=0.10, enter_high=0.20)
    rank_b = rank_tuple_for_metrics(b, enter_low=0.10, enter_high=0.20)
    assert rank_a < rank_b
