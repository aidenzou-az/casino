import pytest

from src.costs import compute_costs


def test_costs_in_probability_units() -> None:
    out = compute_costs(
        spread=0.012,
        est_taker_fee=0.001,
        est_maker_friction=0.003,
        est_slippage=0.004,
        c_floor=0.02,
        m0=0.01,
        p_win=0.64,
    )

    assert out.c_dynamic == pytest.approx(0.012 + 0.003)
    assert out.c_final == pytest.approx(0.02)
    assert out.limit_max == pytest.approx(0.64 - (0.02 + 0.01))


def test_costs_optionally_include_slippage() -> None:
    out = compute_costs(
        spread=0.012,
        est_taker_fee=0.001,
        est_maker_friction=0.003,
        est_slippage=0.004,
        c_floor=0.02,
        m0=0.01,
        p_win=0.64,
        slippage_in_cost=True,
    )
    assert out.c_dynamic == pytest.approx(0.012 + 0.003 + 0.004)


def test_rejects_usd_like_costs_outside_probability_space() -> None:
    with pytest.raises(ValueError):
        compute_costs(
            spread=2.0,  # invalid in [0,1] cost space
            est_taker_fee=0.001,
            est_maker_friction=0.003,
            est_slippage=0.004,
            c_floor=0.02,
            m0=0.01,
            p_win=0.64,
        )
