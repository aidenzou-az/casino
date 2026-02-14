from __future__ import annotations

from src.calibration.replay import parse_replay_tick, parity_summary
from src.calibration.types import ParamSet
from src.decision import DecisionInputs, evaluate_entry


def _row_from_inputs(ts: int, inputs: DecisionInputs) -> dict:
    outcome = evaluate_entry(inputs)
    return {
        "timestamps": ts,
        "strike": inputs.strike,
        "P_now": inputs.p_now,
        "m": inputs.m,
        "sigma_used": inputs.sigma_used,
        "b": inputs.slope_b,
        "drawdown_from_high_5m": inputs.drawdown_from_high_5m,
        "bounce_from_low_5m": inputs.bounce_from_low_5m,
        "Spread": inputs.spread_up,
        "Q_exec_size": inputs.q_exec_up,
        "Est_Slippage": inputs.est_slippage_up,
        "decision": outcome.action,
        "decision_reason": outcome.reason,
        "execution_actions": [{"action": "fill"}] if outcome.action.startswith("ENTER_") else [],
    }


def test_replay_parity_matches_logged_decisions() -> None:
    params = ParamSet(
        delta_oracle=3.0,
        k_vol_buffer=0.6,
        sigma_floor=0.0002,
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

    base_kwargs = {
        "sigma_floor": params.sigma_floor,
        "k": params.k_vol_buffer,
        "delta_oracle": params.delta_oracle,
        "dd_th": params.drawdown_threshold,
        "bb_th": params.bounce_threshold,
        "est_taker_fee": params.est_taker_fee,
        "est_maker_friction": params.est_maker_friction,
        "c_floor": params.c_floor,
        "m0": params.m0,
        "spread_down": 0.01,
        "q_exec_down": 0.45,
        "est_slippage_down": 0.002,
    }

    rows = [
        _row_from_inputs(
            1_770_000_001,
            DecisionInputs(
                strike=100.0,
                p_now=101.0,
                m=5.0,
                sigma_used=0.0003,
                slope_b=0.0,
                drawdown_from_high_5m=0.0,
                bounce_from_low_5m=0.0,
                spread_up=0.01,
                q_exec_up=0.45,
                est_slippage_up=0.002,
                **base_kwargs,
            ),
        ),
        _row_from_inputs(
            1_770_000_002,
            DecisionInputs(
                strike=100.0,
                p_now=130.0,
                m=5.0,
                sigma_used=0.0004,
                slope_b=0.1,
                drawdown_from_high_5m=0.0,
                bounce_from_low_5m=0.0,
                spread_up=0.01,
                q_exec_up=0.55,
                est_slippage_up=0.003,
                **base_kwargs,
            ),
        ),
        _row_from_inputs(
            1_770_000_003,
            DecisionInputs(
                strike=100.0,
                p_now=115.0,
                m=2.0,
                sigma_used=0.001,
                slope_b=0.0,
                drawdown_from_high_5m=0.0,
                bounce_from_low_5m=0.0,
                spread_up=0.02,
                q_exec_up=0.99,
                est_slippage_up=0.01,
                **base_kwargs,
            ),
        ),
    ]

    ticks = [parse_replay_tick(row) for row in rows]
    ticks = [t for t in ticks if t is not None]

    summary = parity_summary(ticks, params)

    assert summary["parity_diff"]["comparable_ticks"] == 3
    assert summary["parity_diff"]["action_match_rate"] == 1.0
    assert summary["parity_diff"]["reason_match_rate"] == 1.0
    assert summary["parity_diff"]["enter_rate_abs_diff"] == 0.0
