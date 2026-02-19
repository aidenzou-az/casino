from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class BotConfig:
    mode: str = "phase1"
    log_path: Path = Path("logs/bot.jsonl")
    report_log_path: Path = Path("logs/reports.jsonl")

    slug_prefix: str = "btc-updown-15m-"
    epoch_seconds: int = 900

    sigma_floor: float = 0.00015
    k_vol_buffer: float = 3.0
    delta_oracle: float = 15.0

    drawdown_threshold: float = 50.0
    bounce_threshold: float = 50.0
    drift_suppress_factor: float = 0.3

    c_floor: float = 0.02
    m0: float = 0.01
    est_taker_fee: float = 0.0
    est_maker_friction: float = 0.003

    toxic_floor: float = 20.0
    toxic_cap: float = 120.0

    max_chase_per_epoch: int = 3
    max_chase_ticks: int = 2
    min_order_alive_ms: int = 500
    cancel_timeout_ms: int = 1500

    trade_size: float = 10.0
    position_sizer_enabled: bool = False
    sizing_mode: str = "hybrid"
    capital_allocated_usdc: float = 1000.0
    lambda_kelly: float = 0.2
    risk_min_usdc: float = 10.0
    risk_max_usdc: float = 50.0
    max_loss_per_trade_usdc: float = 20.0
    edge_min: float = 0.01
    edge_mid: float = 0.03
    edge_high: float = 0.05
    qexec_iter_max: int = 5
    qexec_iter_tol: float = 0.01
    qexec_retry_scale: float = 0.8
    qexec_retry_max: int = 1
    nonconverge_policy: str = "epoch_safe_mode"
    slippage_gate_mode: str = "from_qexec"

    market_api_base: str = "https://gamma-api.polymarket.com"
    clob_api_base: str = "https://clob.polymarket.com"

    proxy_poll_interval_s: float = 1.0
    decision_interval_s: float = 1.0
    price_source_timeout_s: float = 2.0
    rtds_url: str = "wss://ws-live-data.polymarket.com"
    rtds_symbol: str = "btc/usd"
    rtds_max_stale_s: float = 5.0
    slack_webhook_url: str = ""
    slack_enabled: bool = False
    slack_timeout_s: float = 3.0
    paper_seed: int = 7
    phase2_engine: str = "legacy"
    shadow_mode_enabled: bool = False
    shadow_latency_logn_mu_ms: float = 120.0
    shadow_latency_logn_sigma: float = 0.6
    shadow_tick_epsilon_mult: float = 1.0
    shadow_p_fill_when_touch: float = 0.0
    shadow_match_snapshot_policy: str = "nearest_or_next"
    multi_strategy_enabled: bool = False
    multi_profiles_path: Path = Path("configs/paper_profiles.json")
    collector_log_path: Path = Path("logs/collector_shared.jsonl")
    fanout_queue_maxsize: int = 2
    strategy_tick_timeout_ms: int = 700
    consumer_drop_policy: str = "drop_oldest_keep_latest"
    v24_enabled: bool = False
    data_lake_root: Path = Path("data_lake")
    recorder_queue_size: int = 20000
    recorder_flush_rows: int = 10000
    recorder_flush_sec: float = 60.0
    wfo_interval_hours: int = 4
    wfo_window_hours: int = 72
    wfo_min_valid_ticks: int = 1000
    challenge_eval_hours: int = 24
    promote_pnl_ratio_min: float = 1.05
    require_dd_improvement: bool = True
    v24_autopromote_enabled: bool = False
    live_config_path: Path = Path("configs/v24_live_config.json")
    hyp_stage15_enabled: bool = True
    hyp_stage15_window_hours: int = 4
    hyp_stage2_forward_hours: int = 4
    hyp_stage15_pnl_floor_ratio: float = 0.70
    hyp_stage2_pnl_noninferior_ratio: float = 0.98
    hyp_stage2_dd_tolerance_ratio: float = 1.05
    hyp_stage2_fill_rate_floor_ratio: float = 0.80
    hyp_single_active_challenger: bool = True

    @staticmethod
    def from_env() -> "BotConfig":
        phase2_engine_raw = os.getenv("BOT_PHASE2_ENGINE")
        shadow_enabled_raw = os.getenv("BOT_SHADOW_MODE_ENABLED")

        if phase2_engine_raw is None:
            if shadow_enabled_raw is None:
                phase2_engine = "legacy"
            else:
                shadow_flag = shadow_enabled_raw.lower() in {"1", "true", "yes", "y"}
                phase2_engine = "shadow_v23" if shadow_flag else "legacy"
        else:
            phase2_engine = phase2_engine_raw.lower()
        if phase2_engine not in {"legacy", "shadow_v23"}:
            raise ValueError(f"BOT_PHASE2_ENGINE must be one of legacy|shadow_v23, got {phase2_engine!r}")

        if shadow_enabled_raw is None:
            shadow_mode_enabled = phase2_engine == "shadow_v23"
        else:
            shadow_mode_enabled = shadow_enabled_raw.lower() in {"1", "true", "yes", "y"}

        if shadow_mode_enabled != (phase2_engine == "shadow_v23"):
            raise ValueError(
                "BOT_PHASE2_ENGINE and BOT_SHADOW_MODE_ENABLED are inconsistent. "
                "Use legacy+false or shadow_v23+true."
            )

        shadow_match_snapshot_policy = os.getenv("BOT_SHADOW_MATCH_SNAPSHOT_POLICY", "nearest_or_next").lower()
        if shadow_match_snapshot_policy not in {"nearest_or_next"}:
            raise ValueError(
                "BOT_SHADOW_MATCH_SNAPSHOT_POLICY must be 'nearest_or_next' for v2.3, "
                f"got {shadow_match_snapshot_policy!r}"
            )

        shadow_p_fill_when_touch = float(os.getenv("BOT_SHADOW_P_FILL_WHEN_TOUCH", "0.0"))
        if not (0.0 <= shadow_p_fill_when_touch <= 1.0):
            raise ValueError(
                f"BOT_SHADOW_P_FILL_WHEN_TOUCH must be in [0,1], got {shadow_p_fill_when_touch}"
            )
        consumer_drop_policy = os.getenv("BOT_CONSUMER_DROP_POLICY", "drop_oldest_keep_latest").lower()
        if consumer_drop_policy not in {"drop_oldest_keep_latest"}:
            raise ValueError(
                f"BOT_CONSUMER_DROP_POLICY must be drop_oldest_keep_latest, got {consumer_drop_policy!r}"
            )

        return BotConfig(
            mode=os.getenv("BOT_MODE", "phase1").lower(),
            log_path=Path(os.getenv("BOT_LOG_PATH", "logs/bot.jsonl")),
            report_log_path=Path(os.getenv("BOT_REPORT_LOG_PATH", "logs/reports.jsonl")),
            slug_prefix=os.getenv("BOT_SLUG_PREFIX", "btc-updown-15m-"),
            epoch_seconds=int(os.getenv("BOT_EPOCH_SECONDS", "900")),
            sigma_floor=float(os.getenv("BOT_SIGMA_FLOOR", "0.00015")),
            k_vol_buffer=float(os.getenv("BOT_K", "3.0")),
            delta_oracle=float(os.getenv("BOT_DELTA_ORACLE", "15.0")),
            drawdown_threshold=float(os.getenv("BOT_DD_TH", "50.0")),
            bounce_threshold=float(os.getenv("BOT_BB_TH", "50.0")),
            drift_suppress_factor=float(os.getenv("BOT_DRIFT_SUPPRESS_FACTOR", "0.3")),
            c_floor=float(os.getenv("BOT_C_FLOOR", "0.02")),
            m0=float(os.getenv("BOT_M0", "0.01")),
            est_taker_fee=float(os.getenv("BOT_EST_TAKER_FEE", "0.0")),
            est_maker_friction=float(os.getenv("BOT_EST_MAKER_FRICTION", "0.003")),
            toxic_floor=float(os.getenv("BOT_TOXIC_FLOOR", "20.0")),
            toxic_cap=float(os.getenv("BOT_TOXIC_CAP", "120.0")),
            max_chase_per_epoch=int(os.getenv("BOT_MAX_CHASE_PER_EPOCH", "3")),
            max_chase_ticks=int(os.getenv("BOT_MAX_CHASE_TICKS", "2")),
            min_order_alive_ms=int(os.getenv("BOT_MIN_ORDER_ALIVE_MS", "500")),
            cancel_timeout_ms=int(os.getenv("BOT_CANCEL_TIMEOUT_MS", "1500")),
            trade_size=float(os.getenv("BOT_TRADE_SIZE", "10.0")),
            position_sizer_enabled=os.getenv("BOT_POSITION_SIZER_ENABLED", "false").lower()
            in {"1", "true", "yes", "y"},
            sizing_mode=os.getenv("BOT_SIZING_MODE", "hybrid").lower(),
            capital_allocated_usdc=float(os.getenv("BOT_CAPITAL_ALLOCATED_USDC", "1000")),
            lambda_kelly=float(os.getenv("BOT_LAMBDA_KELLY", "0.2")),
            risk_min_usdc=float(os.getenv("BOT_RISK_MIN_USDC", "10")),
            risk_max_usdc=float(os.getenv("BOT_RISK_MAX_USDC", "50")),
            max_loss_per_trade_usdc=float(os.getenv("BOT_MAX_LOSS_PER_TRADE_USDC", "20")),
            edge_min=float(os.getenv("BOT_EDGE_MIN", "0.01")),
            edge_mid=float(os.getenv("BOT_EDGE_MID", "0.03")),
            edge_high=float(os.getenv("BOT_EDGE_HIGH", "0.05")),
            qexec_iter_max=int(os.getenv("BOT_QEXEC_ITER_MAX", "5")),
            qexec_iter_tol=float(os.getenv("BOT_QEXEC_ITER_TOL", "0.01")),
            qexec_retry_scale=float(os.getenv("BOT_QEXEC_RETRY_SCALE", "0.8")),
            qexec_retry_max=int(os.getenv("BOT_QEXEC_RETRY_MAX", "1")),
            nonconverge_policy=os.getenv("BOT_NONCONVERGE_POLICY", "epoch_safe_mode").lower(),
            slippage_gate_mode=os.getenv("BOT_SLIPPAGE_GATE_MODE", "from_qexec").lower(),
            market_api_base=os.getenv("BOT_MARKET_API_BASE", "https://gamma-api.polymarket.com"),
            clob_api_base=os.getenv("BOT_CLOB_API_BASE", "https://clob.polymarket.com"),
            proxy_poll_interval_s=float(os.getenv("BOT_PROXY_POLL_INTERVAL_S", "1.0")),
            decision_interval_s=float(os.getenv("BOT_DECISION_INTERVAL_S", "1.0")),
            price_source_timeout_s=float(os.getenv("BOT_PRICE_SOURCE_TIMEOUT_S", "2.0")),
            rtds_url=os.getenv("BOT_RTDS_URL", "wss://ws-live-data.polymarket.com"),
            rtds_symbol=os.getenv("BOT_RTDS_SYMBOL", "btc/usd"),
            rtds_max_stale_s=float(os.getenv("BOT_RTDS_MAX_STALE_S", "5.0")),
            slack_webhook_url=os.getenv("BOT_SLACK_WEBHOOK_URL", ""),
            slack_enabled=os.getenv("BOT_SLACK_ENABLED", "false").lower() in {"1", "true", "yes", "y"},
            slack_timeout_s=float(os.getenv("BOT_SLACK_TIMEOUT_S", "3.0")),
            paper_seed=int(os.getenv("BOT_PAPER_SEED", "7")),
            phase2_engine=phase2_engine,
            shadow_mode_enabled=shadow_mode_enabled,
            shadow_latency_logn_mu_ms=float(os.getenv("BOT_SHADOW_LATENCY_LOGN_MU_MS", "120")),
            shadow_latency_logn_sigma=float(os.getenv("BOT_SHADOW_LATENCY_LOGN_SIGMA", "0.6")),
            shadow_tick_epsilon_mult=float(os.getenv("BOT_SHADOW_TICK_EPSILON_MULT", "1.0")),
            shadow_p_fill_when_touch=shadow_p_fill_when_touch,
            shadow_match_snapshot_policy=shadow_match_snapshot_policy,
            multi_strategy_enabled=os.getenv("BOT_MULTI_STRATEGY_ENABLED", "false").lower()
            in {"1", "true", "yes", "y"},
            multi_profiles_path=Path(os.getenv("BOT_MULTI_PROFILES_PATH", "configs/paper_profiles.json")),
            collector_log_path=Path(os.getenv("BOT_COLLECTOR_LOG_PATH", "logs/collector_shared.jsonl")),
            fanout_queue_maxsize=max(1, int(os.getenv("BOT_FANOUT_QUEUE_MAXSIZE", "2"))),
            strategy_tick_timeout_ms=max(50, int(os.getenv("BOT_STRATEGY_TICK_TIMEOUT_MS", "700"))),
            consumer_drop_policy=consumer_drop_policy,
            v24_enabled=os.getenv("BOT_V24_ENABLED", "false").lower() in {"1", "true", "yes", "y"},
            data_lake_root=Path(os.getenv("BOT_DATA_LAKE_ROOT", "data_lake")),
            recorder_queue_size=max(100, int(os.getenv("BOT_RECORDER_QUEUE_SIZE", "20000"))),
            recorder_flush_rows=max(1, int(os.getenv("BOT_RECORDER_FLUSH_ROWS", "10000"))),
            recorder_flush_sec=max(1.0, float(os.getenv("BOT_RECORDER_FLUSH_SEC", "60"))),
            wfo_interval_hours=max(1, int(os.getenv("BOT_WFO_INTERVAL_HOURS", "4"))),
            wfo_window_hours=max(24, int(os.getenv("BOT_WFO_WINDOW_HOURS", "72"))),
            wfo_min_valid_ticks=max(10, int(os.getenv("BOT_WFO_MIN_VALID_TICKS", "1000"))),
            challenge_eval_hours=max(1, int(os.getenv("BOT_CHALLENGE_EVAL_HOURS", "24"))),
            promote_pnl_ratio_min=max(1.0, float(os.getenv("BOT_PROMOTE_PNL_RATIO_MIN", "1.05"))),
            require_dd_improvement=os.getenv("BOT_REQUIRE_DD_IMPROVEMENT", "true").lower()
            in {"1", "true", "yes", "y"},
            v24_autopromote_enabled=os.getenv("BOT_V24_AUTOPROMOTE_ENABLED", "false").lower()
            in {"1", "true", "yes", "y"},
            live_config_path=Path(os.getenv("BOT_V24_LIVE_CONFIG_PATH", "configs/v24_live_config.json")),
            hyp_stage15_enabled=os.getenv("BOT_HYP_STAGE15_ENABLED", "true").lower() in {"1", "true", "yes", "y"},
            hyp_stage15_window_hours=max(1, int(os.getenv("BOT_HYP_STAGE15_WINDOW_HOURS", "4"))),
            hyp_stage2_forward_hours=max(1, int(os.getenv("BOT_HYP_STAGE2_FORWARD_HOURS", "4"))),
            hyp_stage15_pnl_floor_ratio=max(0.0, float(os.getenv("BOT_HYP_STAGE15_PNL_FLOOR_RATIO", "0.70"))),
            hyp_stage2_pnl_noninferior_ratio=max(0.0, float(os.getenv("BOT_HYP_STAGE2_PNL_NONINFERIOR_RATIO", "0.98"))),
            hyp_stage2_dd_tolerance_ratio=max(0.0, float(os.getenv("BOT_HYP_STAGE2_DD_TOLERANCE_RATIO", "1.05"))),
            hyp_stage2_fill_rate_floor_ratio=max(0.0, float(os.getenv("BOT_HYP_STAGE2_FILL_RATE_FLOOR_RATIO", "0.80"))),
            hyp_single_active_challenger=os.getenv("BOT_HYP_SINGLE_ACTIVE_CHALLENGER", "true").lower()
            in {"1", "true", "yes", "y"},
        )
