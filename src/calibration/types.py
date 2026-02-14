from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(frozen=True)
class CalibrationSpec:
    window_hours: int = 72
    objective: str = "fills"
    enter_low: float = 0.10
    enter_high: float = 0.20
    scope: str = "full"
    seed: int = 7
    workers: int = 4
    candidates: int = 1200
    top_k_per_worker: int = 30


@dataclass(frozen=True)
class ParamSet:
    delta_oracle: float
    k_vol_buffer: float
    sigma_floor: float

    drawdown_threshold: float
    bounce_threshold: float
    drift_suppress_factor: float

    c_floor: float
    m0: float
    est_maker_friction: float
    est_taker_fee: float

    trade_size: float
    toxic_floor: float
    toxic_cap: float

    def to_env_map(self) -> dict[str, str]:
        return {
            "BOT_DELTA_ORACLE": f"{self.delta_oracle:.8f}",
            "BOT_K": f"{self.k_vol_buffer:.8f}",
            "BOT_SIGMA_FLOOR": f"{self.sigma_floor:.8f}",
            "BOT_DD_TH": f"{self.drawdown_threshold:.8f}",
            "BOT_BB_TH": f"{self.bounce_threshold:.8f}",
            "BOT_DRIFT_SUPPRESS_FACTOR": f"{self.drift_suppress_factor:.8f}",
            "BOT_C_FLOOR": f"{self.c_floor:.8f}",
            "BOT_M0": f"{self.m0:.8f}",
            "BOT_EST_MAKER_FRICTION": f"{self.est_maker_friction:.8f}",
            "BOT_EST_TAKER_FEE": f"{self.est_taker_fee:.8f}",
            "BOT_TRADE_SIZE": f"{self.trade_size:.8f}",
            "BOT_TOXIC_FLOOR": f"{self.toxic_floor:.8f}",
            "BOT_TOXIC_CAP": f"{self.toxic_cap:.8f}",
        }


@dataclass(frozen=True)
class ReplayTick:
    ts: int
    strike: float
    p_now: float
    m: float
    sigma_used: float
    slope_b: float
    drawdown_from_high_5m: float
    bounce_from_low_5m: float

    spread_up: float
    spread_down: float
    q_exec_up: float
    q_exec_down: float
    est_slippage_up: float
    est_slippage_down: float

    logged_decision: str | None = None
    logged_reason: str | None = None
    logged_execution_actions: list[dict] = field(default_factory=list)


@dataclass(frozen=True)
class ReplayMetrics:
    ticks: int
    enter_count: int
    fill_count: int
    cancel_count: int
    replace_count: int
    safe_mode_count: int
    unit_error_count: int

    enter_rate: float
    avg_limit_headroom: float
    blocker_ratio: float
    q_exec_finite_rate: float

    decision_counts: dict[str, int]
    blocker_reason_counts: dict[str, int]

    double_open_incident: int = 0
    atomic_replace_violation: int = 0


@dataclass(frozen=True)
class CandidateScore:
    params: ParamSet
    train_metrics: ReplayMetrics
    validate_metrics: ReplayMetrics
    feasible: bool
    reject_reason: str | None
    rank_tuple: tuple[float, float, float, float, float]


@dataclass(frozen=True)
class WalkforwardFold:
    name: str
    train_start_ts: int
    train_end_ts: int
    val_start_ts: int
    val_end_ts: int


@dataclass(frozen=True)
class RobustScore:
    params: ParamSet
    robust_score: float
    mean_fill_count: float
    std_fill_count: float
    mean_enter_rate: float
    std_enter_rate: float
    stress_penalty: float
    fold_metrics: list[ReplayMetrics]
