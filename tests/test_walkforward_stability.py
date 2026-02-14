from __future__ import annotations

from src.calibration.robustness import build_walkforward_folds, evaluate_robustness
from src.calibration.search import evaluate_candidate
from src.calibration.types import CalibrationSpec, ParamSet, ReplayTick


def _ticks_72h() -> list[ReplayTick]:
    start = 1_770_000_000
    ticks: list[ReplayTick] = []
    for i in range(144):  # one tick every 30 minutes over ~72h
        ts = start + (i * 1800)
        p_now = 104.0 if i % 3 else 116.0
        m = 6.0 if i % 5 else 1.2
        ticks.append(
            ReplayTick(
                ts=ts,
                strike=100.0,
                p_now=p_now,
                m=m,
                sigma_used=0.0008,
                slope_b=0.02,
                drawdown_from_high_5m=20.0,
                bounce_from_low_5m=20.0,
                spread_up=0.01,
                spread_down=0.01,
                q_exec_up=0.55,
                q_exec_down=0.55,
                est_slippage_up=0.003,
                est_slippage_down=0.003,
                logged_decision=None,
                logged_reason=None,
                logged_execution_actions=[],
            )
        )
    return ticks


def test_walkforward_and_robustness_outputs_scores() -> None:
    ticks = _ticks_72h()
    folds = build_walkforward_folds(ticks)
    assert len(folds) == 3

    spec = CalibrationSpec(enter_low=0.10, enter_high=0.20)

    p1 = ParamSet(
        delta_oracle=2.0,
        k_vol_buffer=0.3,
        sigma_floor=0.0001,
        drawdown_threshold=50.0,
        bounce_threshold=50.0,
        drift_suppress_factor=0.3,
        c_floor=0.02,
        m0=0.01,
        est_maker_friction=0.003,
        est_taker_fee=0.0,
        trade_size=5.0,
        toxic_floor=20.0,
        toxic_cap=120.0,
    )
    p2 = ParamSet(
        delta_oracle=30.0,
        k_vol_buffer=3.5,
        sigma_floor=0.0015,
        drawdown_threshold=120.0,
        bounce_threshold=120.0,
        drift_suppress_factor=0.5,
        c_floor=0.04,
        m0=0.02,
        est_maker_friction=0.01,
        est_taker_fee=0.005,
        trade_size=15.0,
        toxic_floor=40.0,
        toxic_cap=150.0,
    )

    train = ticks[:100]
    val = ticks[100:]

    c1 = evaluate_candidate(p1, train, val, spec)
    c2 = evaluate_candidate(p2, train, val, spec)

    scored = evaluate_robustness([c1, c2], ticks=ticks, spec=spec)

    assert len(scored) == 2
    assert scored[0].robust_score >= scored[1].robust_score
    assert len(scored[0].fold_metrics) >= 1
