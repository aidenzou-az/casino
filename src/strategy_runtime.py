from __future__ import annotations

import math
import time
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from .config import BotConfig
from .costs import CostBreakdown
from .data_proxy import ProxyPriceWindow
from .decision import DecisionInputs, evaluate_entry, evaluate_signal
from .execution import EngineState, ExecutionEngine
from .fanout import FanoutEnvelope
from .features import compute_drawdown_bounce, regression_slope_per_minute
from .logger import JsonlLogger
from .orderbook import estimate_slippage, q_exec, spread
from .phase2_engine import Phase2Engine, build_phase2_engine
from .position_sizer import PositionSizer, SizingInputs, SizingResult
from .reporting import ReportGenerator
from .runtime_common import ActiveEntryContext, best_post_only_price, costs_dict
from .slack_reporter import SlackWebhookSink
from .strike import StrikeTracker
from .utils_time import minutes_remaining
from .v24.recorder_client import RecorderPipeline, build_recorder_pipeline


@dataclass(frozen=True)
class StrategySpec:
    strategy_id: str
    phase2_engine: str
    position_sizer_enabled: bool
    log_path: str
    report_log_path: str
    slack_enabled: bool
    env_overrides: dict[str, str | float | int | bool]


class StrategyRuntime:
    def __init__(self, base_config: BotConfig, spec: StrategySpec) -> None:
        self.strategy_id = spec.strategy_id
        self.config = _config_from_spec(base_config, spec)

        self.logger = JsonlLogger(Path(spec.log_path))
        self.recorder_pipeline: RecorderPipeline = build_recorder_pipeline(
            self.config,
            strategy_id=self.strategy_id,
            mode=self.config.mode,
            log_path=Path(spec.log_path),
        )
        self.recorder = self.recorder_pipeline.client
        self.report_logger = JsonlLogger(Path(spec.report_log_path))
        self.slack_sink = SlackWebhookSink(
            webhook_url=self.config.slack_webhook_url,
            enabled=(spec.slack_enabled and bool(self.config.slack_webhook_url)),
            timeout_s=self.config.slack_timeout_s,
        )
        self.reporter = ReportGenerator(self.report_logger, sink=self.slack_sink)

        self.proxy_window = ProxyPriceWindow(sigma_floor=self.config.sigma_floor)
        self.strike_tracker = StrikeTracker(default_epoch_seconds=self.config.epoch_seconds)
        self.phase2_engine: Phase2Engine | None = build_phase2_engine(self.config) if self.config.mode == "phase2" else None

        self.engine = ExecutionEngine(
            max_chase_per_epoch=self.config.max_chase_per_epoch,
            max_chase_ticks=self.config.max_chase_ticks,
            min_order_alive_ms=self.config.min_order_alive_ms,
            cancel_timeout_ms=self.config.cancel_timeout_ms,
            toxic_floor=self.config.toxic_floor,
            toxic_cap=self.config.toxic_cap,
        )
        self.position_sizer = PositionSizer()

        self.last_epoch_id: int | None = None
        self.active_entry: ActiveEntryContext | None = None
        self.pending_phase2_actions: list[dict[str, Any]] = []

    async def on_snapshot(self, envelope: FanoutEnvelope, latest_snapshot_seq: int) -> None:
        started = time.perf_counter()
        snapshot = envelope.snapshot
        now = int(snapshot.ts)

        if snapshot.market_meta is not None and snapshot.market_meta.epoch_end_ts != self.last_epoch_id:
            if self.phase2_engine is not None and self.last_epoch_id is not None:
                expired_actions, shadow_rows = self.phase2_engine.on_epoch_end(
                    epoch_end=self.last_epoch_id,
                    now_ts=float(now),
                )
                self.pending_phase2_actions.extend(expired_actions)
                for row in shadow_rows:
                    self.logger.log("shadow_order", row)
            self.engine.on_epoch_start(snapshot.market_meta.epoch_end_ts)
            self.active_entry = None
            self.last_epoch_id = snapshot.market_meta.epoch_end_ts

        execution_actions: list[dict[str, Any]] = self.pending_phase2_actions
        self.pending_phase2_actions = []

        if (not snapshot.collector_ok) or snapshot.market_meta is None or snapshot.p_now is None:
            if self.phase2_engine is not None and self.engine.open_order_id is not None:
                canceled, reason = self.engine.graceful_close_open_order(self.phase2_engine)
                execution_actions.append(
                    {
                        "action": "cancel",
                        "order_id": self.engine.open_order_id,
                        "reason": "COLLECTOR_DEGRADED",
                        "cancelled": canceled,
                        "cancel_reason": reason,
                    }
                )
                if canceled:
                    self.active_entry = None

            consume_ms = (time.perf_counter() - started) * 1000.0
            self._log_epoch(
                {
                    "timestamps": now,
                    "decision_ts": now,
                    "snapshot_seq": snapshot.snapshot_seq,
                    "collector_ts": snapshot.ts,
                    "collector_ok": snapshot.collector_ok,
                    "collector_reason": snapshot.collector_reason,
                    "queue_depth_before": envelope.queue_depth_before,
                    "queue_depth_after": envelope.queue_depth_after,
                    "dropped_oldest_this_tick": envelope.dropped_oldest_this_tick,
                    "dropped_total": envelope.dropped_total,
                    "lag_ticks": max(0, latest_snapshot_seq - snapshot.snapshot_seq),
                    "consume_latency_ms": consume_ms,
                    "staleness_ms": max(0.0, (time.time() - float(snapshot.ts)) * 1000.0),
                    "timed_out": False,
                    "discovered_slug": None if snapshot.market_meta is None else snapshot.market_meta.slug,
                    "conditionId": None if snapshot.market_meta is None else snapshot.market_meta.condition_id,
                    "tokenIds": (
                        None
                        if snapshot.market_meta is None
                        else {
                            "UP": snapshot.market_meta.up_token_id,
                            "DOWN": snapshot.market_meta.down_token_id,
                        }
                    ),
                    "epoch_end": None if snapshot.market_meta is None else snapshot.market_meta.epoch_end_ts,
                    "epoch_start": None if snapshot.market_meta is None else snapshot.market_meta.epoch_start_ts,
                    "P_now": snapshot.p_now,
                    "proxy_source": snapshot.price_source,
                    "proxy_error": snapshot.price_error,
                    "orderbook_source": snapshot.orderbook_source,
                    "decision": "SAFE_MODE",
                    "decision_reason": "COLLECTOR_DEGRADED",
                    "execution_actions": execution_actions,
                    "execution_state": self.engine.state.value,
                    "chase_count": self.engine.chase_count,
                    "chase_ticks": self.engine.chase_ticks,
                    "open_order_id": self.engine.open_order_id,
                    "epoch_has_confirmed_entry": self.engine.epoch_has_confirmed_entry,
                    "safe_mode_reason": self.engine.safe_mode_reason,
                    "strategy_id": self.strategy_id,
                }
            )
            return

        market = snapshot.market_meta
        p_now = float(snapshot.p_now)
        ob_up = snapshot.ob_up
        ob_down = snapshot.ob_down

        if ob_up is None or ob_down is None:
            consume_ms = (time.perf_counter() - started) * 1000.0
            self._log_epoch(
                {
                    "timestamps": now,
                    "decision_ts": now,
                    "snapshot_seq": snapshot.snapshot_seq,
                    "collector_ts": snapshot.ts,
                    "collector_ok": False,
                    "collector_reason": "ORDERBOOK_MISSING",
                    "queue_depth_before": envelope.queue_depth_before,
                    "queue_depth_after": envelope.queue_depth_after,
                    "dropped_oldest_this_tick": envelope.dropped_oldest_this_tick,
                    "dropped_total": envelope.dropped_total,
                    "lag_ticks": max(0, latest_snapshot_seq - snapshot.snapshot_seq),
                    "consume_latency_ms": consume_ms,
                    "staleness_ms": max(0.0, (time.time() - float(snapshot.ts)) * 1000.0),
                    "timed_out": False,
                    "discovered_slug": market.slug,
                    "conditionId": market.condition_id,
                    "tokenIds": {"UP": market.up_token_id, "DOWN": market.down_token_id},
                    "epoch_end": market.epoch_end_ts,
                    "epoch_start": market.epoch_start_ts,
                    "P_now": p_now,
                    "proxy_source": snapshot.price_source,
                    "proxy_error": snapshot.price_error,
                    "orderbook_source": snapshot.orderbook_source,
                    "decision": "SAFE_MODE",
                    "decision_reason": "COLLECTOR_DEGRADED",
                    "execution_actions": execution_actions,
                    "execution_state": self.engine.state.value,
                    "chase_count": self.engine.chase_count,
                    "chase_ticks": self.engine.chase_ticks,
                    "open_order_id": self.engine.open_order_id,
                    "epoch_has_confirmed_entry": self.engine.epoch_has_confirmed_entry,
                    "safe_mode_reason": self.engine.safe_mode_reason,
                    "strategy_id": self.strategy_id,
                }
            )
            return

        self.proxy_window.add_tick(p_now, ts=now)
        sigma = self.proxy_window.sigma(returns_window=60)
        m = minutes_remaining(market.epoch_end_ts, now_ts=now)
        m_eff = max(m, 0.25)

        strike = self.strike_tracker.get(market.epoch_end_ts)
        if strike is None and market.strike_hint is not None and market.strike_hint > 0:
            strike = self.strike_tracker.set_if_missing(market.epoch_end_ts, market.strike_hint)
        if strike is None and snapshot.strike_at_epoch_start is not None:
            strike = self.strike_tracker.set_if_missing(market.epoch_end_ts, snapshot.strike_at_epoch_start)

        if strike is None:
            consume_ms = (time.perf_counter() - started) * 1000.0
            self._log_epoch(
                {
                    "timestamps": now,
                    "decision_ts": now,
                    "snapshot_seq": snapshot.snapshot_seq,
                    "collector_ts": snapshot.ts,
                    "collector_ok": snapshot.collector_ok,
                    "collector_reason": snapshot.collector_reason,
                    "queue_depth_before": envelope.queue_depth_before,
                    "queue_depth_after": envelope.queue_depth_after,
                    "dropped_oldest_this_tick": envelope.dropped_oldest_this_tick,
                    "dropped_total": envelope.dropped_total,
                    "lag_ticks": max(0, latest_snapshot_seq - snapshot.snapshot_seq),
                    "consume_latency_ms": consume_ms,
                    "staleness_ms": max(0.0, (time.time() - float(snapshot.ts)) * 1000.0),
                    "timed_out": False,
                    "discovered_slug": market.slug,
                    "conditionId": market.condition_id,
                    "tokenIds": {"UP": market.up_token_id, "DOWN": market.down_token_id},
                    "epoch_end": market.epoch_end_ts,
                    "epoch_start": market.epoch_start_ts,
                    "strike": None,
                    "P_now": p_now,
                    "proxy_source": snapshot.price_source,
                    "proxy_error": snapshot.price_error,
                    "orderbook_source": snapshot.orderbook_source,
                    "sigma_1s": sigma.sigma_1s,
                    "sigma_1m": sigma.sigma_1m,
                    "sigma_used": sigma.sigma_used,
                    "sigma_floor": self.config.sigma_floor,
                    "m": m,
                    "m_eff": m_eff,
                    "decision": "ABORT",
                    "decision_reason": "STRIKE_UNAVAILABLE",
                    "execution_state": self.engine.state.value,
                    "strategy_id": self.strategy_id,
                }
            )
            return

        prices_5m = self.proxy_window.last_prices(300)
        timestamps_5m = [now - len(prices_5m) + i + 1 for i in range(len(prices_5m))]
        dd_bb = compute_drawdown_bounce(prices_5m)
        slope_b = regression_slope_per_minute(timestamps_5m, prices_5m)

        spread_up = spread(ob_up)
        spread_down = spread(ob_down)
        q_exec_up = q_exec(ob_up, size=self.config.trade_size, side="buy")
        q_exec_down = q_exec(ob_down, size=self.config.trade_size, side="buy")
        slippage_up = estimate_slippage(ob_up, size=self.config.trade_size, side="buy")
        slippage_down = estimate_slippage(ob_down, size=self.config.trade_size, side="buy")

        if self.phase2_engine is not None:
            self.phase2_engine.set_tick_context(
                now_ts=float(now),
                epoch_end=market.epoch_end_ts,
                token_to_snapshot={
                    market.up_token_id: ob_up,
                    market.down_token_id: ob_down,
                },
                token_to_direction={
                    market.up_token_id: "UP",
                    market.down_token_id: "DOWN",
                },
            )

        decision_inputs = DecisionInputs(
            strike=strike,
            p_now=p_now,
            m=m,
            sigma_used=sigma.sigma_used,
            sigma_floor=self.config.sigma_floor,
            k=self.config.k_vol_buffer,
            delta_oracle=self.config.delta_oracle,
            slope_b=slope_b,
            drawdown_from_high_5m=dd_bb.drawdown_from_high_5m,
            bounce_from_low_5m=dd_bb.bounce_from_low_5m,
            dd_th=self.config.drawdown_threshold,
            bb_th=self.config.bounce_threshold,
            spread_up=spread_up,
            spread_down=spread_down,
            q_exec_up=q_exec_up,
            q_exec_down=q_exec_down,
            est_slippage_up=slippage_up,
            est_slippage_down=slippage_down,
            est_taker_fee=self.config.est_taker_fee,
            est_maker_friction=self.config.est_maker_friction,
            c_floor=self.config.c_floor,
            m0=self.config.m0,
            slippage_in_cost=(self.config.slippage_gate_mode == "in_cost"),
        )
        signal_outcome = evaluate_signal(decision_inputs)

        decision_action = signal_outcome.action
        decision_reason = signal_outcome.reason
        decision_direction = signal_outcome.direction
        decision_q_exec = math.inf
        decision_costs: CostBreakdown | None = None
        decision_entry_size = self.config.trade_size
        sizer_result: SizingResult | None = None

        if signal_outcome.action.startswith("ENTER_"):
            if self.config.position_sizer_enabled:
                direction = signal_outcome.direction
                token_id = market.up_token_id if direction == "UP" else market.down_token_id
                direction_book = ob_up if direction == "UP" else ob_down
                direction_spread = spread_up if direction == "UP" else spread_down

                sizer_result = self.position_sizer.size_position(
                    SizingInputs(
                        p_win=signal_outcome.p_win_directional,
                        direction=direction,
                        token_id=token_id,
                        orderbook_direction=direction_book,
                        spread_direction=direction_spread,
                        c_floor=self.config.c_floor,
                        m0=self.config.m0,
                        est_taker_fee=self.config.est_taker_fee,
                        est_maker_friction=self.config.est_maker_friction,
                        capital_allocated_usdc=self.config.capital_allocated_usdc,
                        risk_min_usdc=self.config.risk_min_usdc,
                        risk_max_usdc=self.config.risk_max_usdc,
                        max_loss_per_trade_usdc=self.config.max_loss_per_trade_usdc,
                        lambda_kelly=self.config.lambda_kelly,
                        edge_min=self.config.edge_min,
                        edge_mid=self.config.edge_mid,
                        edge_high=self.config.edge_high,
                        sizing_mode=self.config.sizing_mode,  # type: ignore[arg-type]
                        qexec_iter_max=self.config.qexec_iter_max,
                        qexec_iter_tol=self.config.qexec_iter_tol,
                        qexec_retry_scale=self.config.qexec_retry_scale,
                        qexec_retry_max=self.config.qexec_retry_max,
                        nonconverge_policy=self.config.nonconverge_policy,  # type: ignore[arg-type]
                        tick_size=market.tick_size,
                        min_size=market.min_size,
                        slippage_gate_mode=self.config.slippage_gate_mode,  # type: ignore[arg-type]
                    )
                )

                if (
                    sizer_result.ok
                    and sizer_result.costs is not None
                    and sizer_result.q_exec_final is not None
                    and sizer_result.shares_final is not None
                ):
                    decision_q_exec = sizer_result.q_exec_final
                    decision_costs = sizer_result.costs
                    decision_entry_size = sizer_result.shares_final
                    decision_reason = "PASS"
                else:
                    decision_action = "ABORT"
                    decision_reason = sizer_result.reason if sizer_result is not None else "SIZER_FAILED"
                    if sizer_result is not None:
                        decision_q_exec = (
                            sizer_result.q_exec_final
                            if sizer_result.q_exec_final is not None
                            else math.inf
                        )
                        decision_costs = sizer_result.costs
                        if sizer_result.reason == "NONCONVERGED":
                            if self.config.nonconverge_policy == "global_safe_mode":
                                self.engine.enter_safe_mode("SIZING_NONCONVERGED", global_scope=True)
                                decision_action = "SAFE_MODE"
                            elif self.config.nonconverge_policy == "epoch_safe_mode":
                                self.engine.enter_safe_mode("SIZING_NONCONVERGED", global_scope=False)
                                decision_action = "SAFE_MODE"
            else:
                entry_outcome = evaluate_entry(decision_inputs)
                decision_action = entry_outcome.action
                decision_reason = entry_outcome.reason
                decision_direction = entry_outcome.direction
                decision_q_exec = entry_outcome.q_exec
                decision_costs = entry_outcome.costs

        if self.config.mode == "phase2" and self.phase2_engine is not None:
            if self.engine.open_order_id and self.active_entry is not None:
                active_book = ob_up if self.active_entry.direction == "UP" else ob_down
                fill_actions, shadow_rows = self.phase2_engine.maybe_fill_for_token(
                    token_id=self.active_entry.token_id,
                    snapshot=active_book,
                    tick_size=market.tick_size,
                    now_ts=float(now),
                )
                for row in shadow_rows:
                    self.logger.log("shadow_order", row)

                for fill in fill_actions:
                    if str(fill.get("order_id") or "") == self.engine.open_order_id:
                        closed_id = self.engine.reconcile_order_closed(self.phase2_engine)
                        if closed_id:
                            execution_actions.append({**fill, "order_id": closed_id})
                            self.active_entry = None

            if self.engine.open_order_id and self.active_entry is not None:
                current_open_id = self.engine.open_order_id
                if self.engine.guard_toxic_flow(self.phase2_engine, p_now=p_now):
                    execution_actions.append(
                        {
                            "action": "cancel",
                            "order_id": current_open_id,
                            "reason": "TOXIC_FLOW",
                        }
                    )
                    self.active_entry = None
                else:
                    active_book = ob_up if self.active_entry.direction == "UP" else ob_down
                    q_exec_active = q_exec(active_book, size=self.active_entry.size, side="buy")
                    if not self.engine.guard_ev_during_chase(
                        self.phase2_engine,
                        q_exec_size=q_exec_active,
                        limit_max=self.active_entry.limit_max,
                    ):
                        execution_actions.append(
                            {
                                "action": "cancel",
                                "order_id": current_open_id,
                                "reason": "Q_EXEC_ABOVE_LIMIT_MAX",
                                "q_exec": q_exec_active,
                                "limit_max": self.active_entry.limit_max,
                            }
                        )
                        self.active_entry = None
                    else:
                        desired_price = best_post_only_price(
                            snapshot=active_book,
                            tick_size=market.tick_size,
                            limit_max=self.active_entry.limit_max,
                        )
                        current_order = (
                            self.phase2_engine.get_order(self.engine.open_order_id)
                            if self.engine.open_order_id
                            else None
                        )
                        if current_order is not None and desired_price > current_order.price:
                            replace = self.engine.atomic_replace(
                                self.phase2_engine,
                                token_id=self.active_entry.token_id,
                                new_price=desired_price,
                                size=self.active_entry.size,
                                limit_max=self.active_entry.limit_max,
                            )
                            execution_actions.append(
                                {
                                    "action": "replace",
                                    "old_order_id": current_order.order_id,
                                    "new_order_id": replace.new_order_id,
                                    "replaced": replace.replaced,
                                    "reason": replace.reason,
                                    "desired_price": desired_price,
                                }
                            )
                            if replace.replaced:
                                self.engine.confirm_open(self.phase2_engine)
                            elif replace.reason == "CANCEL_CONFIRM_TIMEOUT":
                                self.active_entry = None

            if (
                decision_action.startswith("ENTER_")
                and decision_costs is not None
                and self.engine.can_enter_new_position()
            ):
                direction = decision_direction
                token_id = market.up_token_id if direction == "UP" else market.down_token_id
                active_book = ob_up if direction == "UP" else ob_down
                ref = self.engine.freeze_toxic_reference(
                    direction=direction,
                    ref_price=p_now,
                    buffer_vol=signal_outcome.buffer_vol,
                )
                proposed = best_post_only_price(
                    snapshot=active_book,
                    tick_size=market.tick_size,
                    limit_max=decision_costs.limit_max,
                )
                order_id = self.engine.place_entry_order(
                    self.phase2_engine,
                    token_id=token_id,
                    proposed_price=proposed,
                    size=decision_entry_size,
                    limit_max=decision_costs.limit_max,
                )
                confirmed = self.engine.confirm_open(self.phase2_engine) if order_id else False
                if confirmed:
                    self.active_entry = ActiveEntryContext(
                        direction=direction,
                        token_id=token_id,
                        limit_max=decision_costs.limit_max,
                        size=decision_entry_size,
                    )
                execution_actions.append(
                    {
                        "action": "place",
                        "order_id": order_id,
                        "direction": direction,
                        "token_id": token_id,
                        "price": proposed,
                        "limit_max": decision_costs.limit_max,
                        "size": decision_entry_size,
                        "confirmed_open": confirmed,
                        "ref_price": ref.ref_price,
                        "toxic_move": ref.toxic_move,
                        "kill_level": ref.kill_level,
                    }
                )

        consume_ms = (time.perf_counter() - started) * 1000.0
        payload = {
            "timestamps": now,
            "decision_ts": now,
            "proxy_price_ts_used_for_sigma": now,
            "snapshot_seq": snapshot.snapshot_seq,
            "collector_ts": snapshot.ts,
            "collector_ok": snapshot.collector_ok,
            "collector_reason": snapshot.collector_reason,
            "queue_depth_before": envelope.queue_depth_before,
            "queue_depth_after": envelope.queue_depth_after,
            "dropped_oldest_this_tick": envelope.dropped_oldest_this_tick,
            "dropped_total": envelope.dropped_total,
            "lag_ticks": max(0, latest_snapshot_seq - snapshot.snapshot_seq),
            "consume_latency_ms": consume_ms,
            "staleness_ms": max(0.0, (time.time() - float(snapshot.ts)) * 1000.0),
            "timed_out": False,
            "discovered_slug": market.slug,
            "conditionId": market.condition_id,
            "tokenIds": {"UP": market.up_token_id, "DOWN": market.down_token_id},
            "epoch_end": market.epoch_end_ts,
            "epoch_start": market.epoch_start_ts,
            "strike": strike,
            "strike_hint": market.strike_hint,
            "question": market.question,
            "P_now": p_now,
            "proxy_source": snapshot.price_source,
            "proxy_error": snapshot.price_error,
            "orderbook_source": snapshot.orderbook_source,
            "sigma_1s": sigma.sigma_1s,
            "sigma_1m": sigma.sigma_1m,
            "sigma_used": sigma.sigma_used,
            "sigma_floor": self.config.sigma_floor,
            "m": m,
            "m_eff": m_eff,
            "Buffer_vol": signal_outcome.buffer_vol,
            "Buffer": signal_outcome.buffer,
            "delta_oracle": self.config.delta_oracle,
            "drawdown_from_high_5m": dd_bb.drawdown_from_high_5m,
            "bounce_from_low_5m": dd_bb.bounce_from_low_5m,
            "b": slope_b,
            "mu": signal_outcome.drift.mu,
            "mu_cap": signal_outcome.drift.mu_cap,
            "p_win_up": signal_outcome.p_win_up,
            "p_win": signal_outcome.p_win_directional,
            "Q_exec_size": decision_q_exec,
            **costs_dict(decision_costs),
            "decision": decision_action,
            "decision_reason": decision_reason,
            "execution_actions": execution_actions,
            "execution_state": self.engine.state.value,
            "chase_count": self.engine.chase_count,
            "chase_ticks": self.engine.chase_ticks,
            "open_order_id": self.engine.open_order_id,
            "epoch_has_confirmed_entry": self.engine.epoch_has_confirmed_entry,
            "safe_mode_reason": self.engine.safe_mode_reason,
            "shadow_mode_enabled": bool(
                self.config.mode == "phase2"
                and (self.config.phase2_engine == "shadow_v23" or self.config.shadow_mode_enabled)
            ),
            "risk_usdc": None if sizer_result is None else sizer_result.risk_usdc,
            "notional_usdc_target": None if sizer_result is None else sizer_result.notional_usdc_target,
            "shares_final": None if sizer_result is None else sizer_result.shares_final,
            "q0": None if sizer_result is None else sizer_result.q0,
            "q_exec_final": None if sizer_result is None else sizer_result.q_exec_final,
            "q_eff_final": None if sizer_result is None else sizer_result.q_eff_final,
            "iterations_used": None if sizer_result is None else sizer_result.iterations_used,
            "retry_used": None if sizer_result is None else sizer_result.retry_used,
            "edge_pre": None if sizer_result is None else sizer_result.edge_pre,
            "edge_bucket": None if sizer_result is None else sizer_result.edge_bucket,
            "f_kelly_star": None if sizer_result is None else sizer_result.f_kelly_star,
            "f_kelly_used": None if sizer_result is None else sizer_result.f_kelly_used,
            "risk_kelly_raw": None if sizer_result is None else sizer_result.risk_kelly_raw,
            "risk_adjust_reason": None if sizer_result is None else sizer_result.risk_adjust_reason,
            "sizer_reason": None if sizer_result is None else sizer_result.reason,
            "strategy_id": self.strategy_id,
        }

        self._log_epoch(payload)
        self.strike_tracker.cleanup(now_ts=now)

    def log_timeout(self, envelope: FanoutEnvelope, latest_snapshot_seq: int, timeout_ms: int) -> None:
        snapshot = envelope.snapshot
        now = int(snapshot.ts)
        payload = {
            "timestamps": now,
            "decision_ts": now,
            "snapshot_seq": snapshot.snapshot_seq,
            "collector_ts": snapshot.ts,
            "collector_ok": snapshot.collector_ok,
            "collector_reason": snapshot.collector_reason,
            "queue_depth_before": envelope.queue_depth_before,
            "queue_depth_after": envelope.queue_depth_after,
            "dropped_oldest_this_tick": envelope.dropped_oldest_this_tick,
            "dropped_total": envelope.dropped_total,
            "lag_ticks": max(0, latest_snapshot_seq - snapshot.snapshot_seq),
            "consume_latency_ms": float(timeout_ms),
            "staleness_ms": max(0.0, (time.time() - float(snapshot.ts)) * 1000.0),
            "timed_out": True,
            "discovered_slug": None if snapshot.market_meta is None else snapshot.market_meta.slug,
            "conditionId": None if snapshot.market_meta is None else snapshot.market_meta.condition_id,
            "tokenIds": (
                None
                if snapshot.market_meta is None
                else {
                    "UP": snapshot.market_meta.up_token_id,
                    "DOWN": snapshot.market_meta.down_token_id,
                }
            ),
            "epoch_end": None if snapshot.market_meta is None else snapshot.market_meta.epoch_end_ts,
            "epoch_start": None if snapshot.market_meta is None else snapshot.market_meta.epoch_start_ts,
            "P_now": snapshot.p_now,
            "proxy_source": snapshot.price_source,
            "proxy_error": snapshot.price_error,
            "orderbook_source": snapshot.orderbook_source,
            "decision": "ABORT",
            "decision_reason": "STRATEGY_TIMEOUT",
            "execution_actions": [],
            "execution_state": self.engine.state.value,
            "chase_count": self.engine.chase_count,
            "chase_ticks": self.engine.chase_ticks,
            "open_order_id": self.engine.open_order_id,
            "epoch_has_confirmed_entry": self.engine.epoch_has_confirmed_entry,
            "safe_mode_reason": self.engine.safe_mode_reason,
            "strategy_id": self.strategy_id,
        }
        self._log_epoch(payload)

    async def shutdown(self) -> None:
        shutdown_order_id = self.engine.open_order_id
        shutdown_cancelled = None
        shutdown_reason = "NO_OPEN_ORDER"
        shutdown_error = None

        if shutdown_order_id is not None and self.phase2_engine is not None:
            try:
                shutdown_cancelled, shutdown_reason = self.engine.graceful_close_open_order(self.phase2_engine)
            except Exception as exc:  # noqa: BLE001
                shutdown_cancelled = False
                shutdown_reason = "SHUTDOWN_CANCEL_EXCEPTION"
                shutdown_error = str(exc)

        self.logger.log(
            "shutdown",
            {
                "mode": self.config.mode,
                "strategy_id": self.strategy_id,
                "open_order_id_before_shutdown": shutdown_order_id,
                "shutdown_cancelled": shutdown_cancelled,
                "shutdown_reason": shutdown_reason,
                "shutdown_error": shutdown_error,
            },
        )
        self.reporter.flush_on_shutdown(now_ts=int(time.time()))
        self.recorder.emit_process_health("shutdown", shutdown_reason=shutdown_reason, shutdown_error=shutdown_error)
        self.recorder_pipeline.stop()

    def _log_epoch(self, payload: dict[str, Any]) -> None:
        self.logger.log("epoch", payload)
        self.reporter.ingest_tick(payload, ts=int(payload.get("timestamps") or time.time()))
        self.reporter.flush_closed_epochs(now_ts=int(payload.get("timestamps") or time.time()))
        self.recorder.emit_tick_snapshot(payload)
        self.recorder.emit_order_events(payload)


def _config_from_spec(base: BotConfig, spec: StrategySpec) -> BotConfig:
    data = asdict(base)
    data["mode"] = "phase2"
    data["phase2_engine"] = spec.phase2_engine
    data["shadow_mode_enabled"] = spec.phase2_engine == "shadow_v23"
    data["position_sizer_enabled"] = spec.position_sizer_enabled
    data["log_path"] = Path(spec.log_path)
    data["report_log_path"] = Path(spec.report_log_path)
    data["slack_enabled"] = bool(spec.slack_enabled)

    for key, value in spec.env_overrides.items():
        if key not in data:
            continue
        if key.endswith("_path"):
            data[key] = Path(str(value))
        else:
            data[key] = value

    return BotConfig(**data)
