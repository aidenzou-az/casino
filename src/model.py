from __future__ import annotations

import math
from dataclasses import dataclass


@dataclass(frozen=True)
class DriftResult:
    mu: float
    mu_cap: float


def clamp(x: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, x))


def effective_time_minutes(m: float) -> float:
    return max(m, 0.25)


def buffer_volatility(p_now: float, sigma_used: float, m_eff: float, k: float) -> float:
    return k * p_now * sigma_used * math.sqrt(m_eff)


def entry_buffer(delta_oracle: float, buffer_vol: float) -> float:
    return delta_oracle + buffer_vol


def compute_drift(
    slope_b: float,
    p_now: float,
    sigma_used: float,
    drawdown_from_high_5m: float,
    bounce_from_low_5m: float,
    dd_th: float,
    bb_th: float,
    suppress_factor: float = 0.3,
) -> DriftResult:
    mu_cap = 2.0 * p_now * sigma_used
    mu = clamp(slope_b, -mu_cap, mu_cap)

    if drawdown_from_high_5m > dd_th and mu > 0:
        mu *= suppress_factor

    if bounce_from_low_5m > bb_th and mu < 0:
        mu *= suppress_factor

    return DriftResult(mu=mu, mu_cap=mu_cap)


def z_score(p_now: float, strike: float, mu: float, m_eff: float, sigma_used: float) -> float:
    denom = p_now * sigma_used * math.sqrt(m_eff)
    if denom <= 0:
        return 0.0
    return ((p_now - strike) + (mu * m_eff)) / denom


def phi(z: float) -> float:
    return 0.5 * (1.0 + math.erf(z / math.sqrt(2.0)))


def win_probability(p_now: float, strike: float, mu: float, m_eff: float, sigma_used: float) -> float:
    return phi(z_score(p_now=p_now, strike=strike, mu=mu, m_eff=m_eff, sigma_used=sigma_used))


def toxic_move(buffer_vol: float, toxic_floor: float, toxic_cap: float) -> float:
    raw = 0.5 * buffer_vol
    return clamp(raw, toxic_floor, toxic_cap)
