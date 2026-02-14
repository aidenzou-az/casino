from __future__ import annotations

import argparse
import asyncio
import math
import signal
import time
from dataclasses import asdict, dataclass
from typing import Any

from .config import BotConfig
from .costs import CostBreakdown
from .data_proxy import ProxyPriceWindow
from .decision import DecisionInputs, evaluate_entry, evaluate_signal
from .discovery import DiscoveredMarket, MarketDiscovery, PolymarketMarketDataSource
from .execution import EngineState, ExecutionEngine
from .features import compute_drawdown_bounce, regression_slope_per_minute
from .logger import JsonlLogger
from .orderbook import (
    OrderBookSnapshot,
    OrderLevel,
    PolymarketOrderBookClient,
    estimate_slippage,
    q_exec,
    spread,
)
from .phase2_engine import Phase2Engine, build_phase2_engine
from .price_feed import RealBTCProxy
from .position_sizer import PositionSizer, SizingInputs, SizingResult
from .reporting import ReportGenerator
from .slack_reporter import SlackWebhookSink
from .strike import StrikeTracker
from .utils_time import minutes_remaining


class SyntheticOrderBookSource:
    async def get_orderbook(self, market: DiscoveredMarket) -> OrderBookSnapshot:
        mid = 0.5
        tick = max(0.001, market.tick_size)
        bids = [OrderLevel(price=mid - tick, size=50), OrderLevel(price=mid - 2 * tick, size=100)]
        asks = [OrderLevel(price=mid + tick, size=50), OrderLevel(price=mid + 2 * tick, size=100)]
        return OrderBookSnapshot(bids=bids, asks=asks)


@dataclass
class ActiveEntryContext:
    direction: str
    token_id: str
    limit_max: float
    size: float


def _best_post_only_price(snapshot: OrderBookSnapshot, tick_size: float, limit_max: float) -> float:
    if snapshot.bids:
        bid = snapshot.bids[0].price
    else:
        bid = 0.5
    return min(limit_max, bid + max(0.0, tick_size))


def _costs_dict(costs: CostBreakdown | None) -> dict[str, Any]:
    if costs is None:
        return {
            "Spread": None,
            "Est_Taker_Fee": None,
            "Est_Maker_Friction": None,
            "Est_Slippage": None,
            "c_floor": None,
            "c_dynamic": None,
            "c_final": None,
            "m0": None,
            "Limit_max": None,
        }

    return {
        "Spread": costs.spread,
        "Est_Taker_Fee": costs.est_taker_fee,
        "Est_Maker_Friction": costs.est_maker_friction,
        "Est_Slippage": costs.est_slippage,
        "c_floor": costs.c_floor,
        "c_dynamic": costs.c_dynamic,
        "c_final": costs.c_final,
        "m0": costs.m0,
        "Limit_max": costs.limit_max,
    }


async def run_bot(config: BotConfig, once: bool = False) -> None:
    logger = JsonlLogger(config.log_path)
    report_logger = JsonlLogger(config.report_log_path)
    slack_sink = SlackWebhookSink(
        webhook_url=config.slack_webhook_url,
        enabled=(config.slack_enabled or bool(config.slack_webhook_url)),
        timeout_s=config.slack_timeout_s,
    )
    reporter = ReportGenerator(report_logger, sink=slack_sink)
    discovery = MarketDiscovery(
        source=PolymarketMarketDataSource(base_url=config.market_api_base),
        slug_prefix=config.slug_prefix,
        epoch_seconds=config.epoch_seconds,
    )

    proxy = RealBTCProxy(
        timeout_s=config.price_source_timeout_s,
        rtds_url=config.rtds_url,
        rtds_symbol=config.rtds_symbol,
        rtds_max_stale_s=config.rtds_max_stale_s,
    )
    proxy_window = ProxyPriceWindow(sigma_floor=config.sigma_floor)
    strike_tracker = StrikeTracker(default_epoch_seconds=config.epoch_seconds)

    synthetic_orderbook = SyntheticOrderBookSource()
    clob_orderbook = PolymarketOrderBookClient(base_url=config.clob_api_base)

    phase2_engine: Phase2Engine | None = build_phase2_engine(config) if config.mode == "phase2" else None
    live_gateway = None
    if config.mode == "phase3":
        try:
            from .live_gateway import build_gateway_from_env

            live_gateway = build_gateway_from_env()
        except Exception as exc:  # noqa: BLE001 - fail closed into safe logging path
            logger.log("startup", {"mode": "phase3", "live_gateway": "DISABLED", "reason": str(exc)})

    engine = ExecutionEngine(
        max_chase_per_epoch=config.max_chase_per_epoch,
        max_chase_ticks=config.max_chase_ticks,
        min_order_alive_ms=config.min_order_alive_ms,
        cancel_timeout_ms=config.cancel_timeout_ms,
        toxic_floor=config.toxic_floor,
        toxic_cap=config.toxic_cap,
    )
    position_sizer = PositionSizer()

    last_epoch_id: int | None = None
    active_entry: ActiveEntryContext | None = None
    last_good_price: float | None = None
    pending_phase2_actions: list[dict[str, Any]] = []

    stop_event = asyncio.Event()

    def _request_stop() -> None:
        stop_event.set()

    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, _request_stop)
        except NotImplementedError:
            pass

    await proxy.start()
    try:
        while not stop_event.is_set():
            now = int(time.time())
            try:
                market = await discovery.discover_market(now_ts=now)
            except Exception as exc:  # noqa: BLE001 - network/endpoint jitter should not crash bot
                payload = {
                    "timestamps": now,
                    "decision": "SAFE_MODE",
                    "reason": "DISCOVERY_ERROR",
                    "discovered_slug": None,
                    "conditionId": None,
                    "tokenIds": None,
                    "epoch_end": None,
                    "execution_state": EngineState.SAFE_MODE.value,
                    "error": str(exc),
                    "execution_actions": [],
                }
                logger.log("epoch", payload)
                reporter.ingest_tick(payload, ts=now)
                reporter.flush_closed_epochs(now_ts=now)
                if once:
                    break
                await asyncio.sleep(config.decision_interval_s)
                continue

            if market is None:
                payload = {
                    "timestamps": now,
                    "decision": "SAFE_MODE",
                    "reason": "DISCOVERY_FAILED",
                    "discovered_slug": None,
                    "conditionId": None,
                    "tokenIds": None,
                    "epoch_end": None,
                    "execution_state": EngineState.SAFE_MODE.value,
                }
                logger.log("epoch", payload)
                reporter.ingest_tick(payload, ts=now)
                reporter.flush_closed_epochs(now_ts=now)
                if once:
                    break
                await asyncio.sleep(config.decision_interval_s)
                continue

            if market.epoch_end_ts != last_epoch_id:
                if phase2_engine is not None and last_epoch_id is not None:
                    expired_actions, shadow_rows = phase2_engine.on_epoch_end(epoch_end=last_epoch_id, now_ts=float(now))
                    pending_phase2_actions.extend(expired_actions)
                    for row in shadow_rows:
                        logger.log("shadow_order", row)
                engine.on_epoch_start(market.epoch_end_ts)
                active_entry = None
                last_epoch_id = market.epoch_end_ts

            execution_actions: list[dict[str, Any]] = pending_phase2_actions
            pending_phase2_actions = []

            price_source = "rtds_chainlink"
            price_error = None
            try:
                p_now = await proxy.get_price()
                last_good_price = p_now
            except Exception as exc:  # noqa: BLE001 - fail closed with stale price if available
                if last_good_price is None:
                    payload = {
                        "timestamps": now,
                        "discovered_slug": market.slug,
                        "conditionId": market.condition_id,
                        "tokenIds": {"UP": market.up_token_id, "DOWN": market.down_token_id},
                        "epoch_end": market.epoch_end_ts,
                        "decision": "SAFE_MODE",
                        "decision_reason": "PROXY_UNAVAILABLE",
                        "execution_state": EngineState.SAFE_MODE.value,
                        "error": str(exc),
                        "execution_actions": [],
                    }
                    logger.log("epoch", payload)
                    reporter.ingest_tick(payload, ts=now)
                    reporter.flush_closed_epochs(now_ts=now)
                    if once:
                        break
                    await asyncio.sleep(config.decision_interval_s)
                    continue
                p_now = last_good_price
                price_source = "stale_last_good"
                price_error = str(exc)

            proxy_window.add_tick(p_now, ts=now)
            sigma = proxy_window.sigma(returns_window=60)
            m = minutes_remaining(market.epoch_end_ts, now_ts=now)
            m_eff = max(m, 0.25)

            strike = strike_tracker.get(market.epoch_end_ts)
            if strike is None and market.strike_hint is not None and market.strike_hint > 0:
                strike = strike_tracker.set_if_missing(market.epoch_end_ts, market.strike_hint)
            if strike is None and market.epoch_start_ts is not None and now >= market.epoch_start_ts:
                try:
                    strike_hist = await proxy.get_price_at(market.epoch_start_ts)
                except Exception:
                    strike_hist = p_now
                strike = strike_tracker.set_if_missing(market.epoch_end_ts, strike_hist)

            if strike is None:
                payload = {
                    "timestamps": now,
                    "discovered_slug": market.slug,
                    "conditionId": market.condition_id,
                    "tokenIds": {"UP": market.up_token_id, "DOWN": market.down_token_id},
                    "epoch_end": market.epoch_end_ts,
                    "epoch_start": market.epoch_start_ts,
                    "strike": None,
                    "P_now": p_now,
                    "proxy_source": price_source,
                    "proxy_error": price_error,
                    "sigma_1s": sigma.sigma_1s,
                    "sigma_1m": sigma.sigma_1m,
                    "sigma_used": sigma.sigma_used,
                    "sigma_floor": config.sigma_floor,
                    "m": m,
                    "m_eff": m_eff,
                    "decision": "ABORT",
                    "decision_reason": "STRIKE_UNAVAILABLE",
                    "execution_state": engine.state.value,
                }
                logger.log("epoch", payload)
                reporter.ingest_tick(payload, ts=now)
                reporter.flush_closed_epochs(now_ts=now)
                if once:
                    break
                await asyncio.sleep(config.decision_interval_s)
                continue

            prices_5m = proxy_window.last_prices(300)
            timestamps_5m = [now - len(prices_5m) + i + 1 for i in range(len(prices_5m))]
            dd_bb = compute_drawdown_bounce(prices_5m)
            slope_b = regression_slope_per_minute(timestamps_5m, prices_5m)

            try:
                ob_up = await clob_orderbook.fetch_orderbook(market.up_token_id)
                ob_down = await clob_orderbook.fetch_orderbook(market.down_token_id)
                orderbook_source = "clob"
            except Exception:  # noqa: BLE001 - fallback for dev environments
                ob_up = await synthetic_orderbook.get_orderbook(market)
                ob_down = ob_up
                orderbook_source = "synthetic"

            spread_up = spread(ob_up)
            spread_down = spread(ob_down)
            q_exec_up = q_exec(ob_up, size=config.trade_size, side="buy")
            q_exec_down = q_exec(ob_down, size=config.trade_size, side="buy")
            slippage_up = estimate_slippage(ob_up, size=config.trade_size, side="buy")
            slippage_down = estimate_slippage(ob_down, size=config.trade_size, side="buy")
            if phase2_engine is not None:
                phase2_engine.set_tick_context(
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
                sigma_floor=config.sigma_floor,
                k=config.k_vol_buffer,
                delta_oracle=config.delta_oracle,
                slope_b=slope_b,
                drawdown_from_high_5m=dd_bb.drawdown_from_high_5m,
                bounce_from_low_5m=dd_bb.bounce_from_low_5m,
                dd_th=config.drawdown_threshold,
                bb_th=config.bounce_threshold,
                spread_up=spread_up,
                spread_down=spread_down,
                q_exec_up=q_exec_up,
                q_exec_down=q_exec_down,
                est_slippage_up=slippage_up,
                est_slippage_down=slippage_down,
                est_taker_fee=config.est_taker_fee,
                est_maker_friction=config.est_maker_friction,
                c_floor=config.c_floor,
                m0=config.m0,
                slippage_in_cost=(config.slippage_gate_mode == "in_cost"),
            )
            signal_outcome = evaluate_signal(decision_inputs)

            decision_action = signal_outcome.action
            decision_reason = signal_outcome.reason
            decision_direction = signal_outcome.direction
            decision_q_exec = math.inf
            decision_costs: CostBreakdown | None = None
            decision_entry_size = config.trade_size
            sizer_result: SizingResult | None = None

            if signal_outcome.action.startswith("ENTER_"):
                if config.position_sizer_enabled:
                    direction = signal_outcome.direction
                    token_id = market.up_token_id if direction == "UP" else market.down_token_id
                    direction_book = ob_up if direction == "UP" else ob_down
                    direction_spread = spread_up if direction == "UP" else spread_down

                    sizer_result = position_sizer.size_position(
                        SizingInputs(
                            p_win=signal_outcome.p_win_directional,
                            direction=direction,
                            token_id=token_id,
                            orderbook_direction=direction_book,
                            spread_direction=direction_spread,
                            c_floor=config.c_floor,
                            m0=config.m0,
                            est_taker_fee=config.est_taker_fee,
                            est_maker_friction=config.est_maker_friction,
                            capital_allocated_usdc=config.capital_allocated_usdc,
                            risk_min_usdc=config.risk_min_usdc,
                            risk_max_usdc=config.risk_max_usdc,
                            max_loss_per_trade_usdc=config.max_loss_per_trade_usdc,
                            lambda_kelly=config.lambda_kelly,
                            edge_min=config.edge_min,
                            edge_mid=config.edge_mid,
                            edge_high=config.edge_high,
                            sizing_mode=config.sizing_mode,  # type: ignore[arg-type]
                            qexec_iter_max=config.qexec_iter_max,
                            qexec_iter_tol=config.qexec_iter_tol,
                            qexec_retry_scale=config.qexec_retry_scale,
                            qexec_retry_max=config.qexec_retry_max,
                            nonconverge_policy=config.nonconverge_policy,  # type: ignore[arg-type]
                            tick_size=market.tick_size,
                            min_size=market.min_size,
                            slippage_gate_mode=config.slippage_gate_mode,  # type: ignore[arg-type]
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
                                if config.nonconverge_policy == "global_safe_mode":
                                    engine.enter_safe_mode("SIZING_NONCONVERGED", global_scope=True)
                                    decision_action = "SAFE_MODE"
                                elif config.nonconverge_policy == "epoch_safe_mode":
                                    engine.enter_safe_mode("SIZING_NONCONVERGED", global_scope=False)
                                    decision_action = "SAFE_MODE"
                else:
                    entry_outcome = evaluate_entry(decision_inputs)
                    decision_action = entry_outcome.action
                    decision_reason = entry_outcome.reason
                    decision_direction = entry_outcome.direction
                    decision_q_exec = entry_outcome.q_exec
                    decision_costs = entry_outcome.costs

            if config.mode == "phase2" and phase2_engine is not None:
                if engine.open_order_id and active_entry is not None:
                    active_book = ob_up if active_entry.direction == "UP" else ob_down
                    fill_actions, shadow_rows = phase2_engine.maybe_fill_for_token(
                        token_id=active_entry.token_id,
                        snapshot=active_book,
                        tick_size=market.tick_size,
                        now_ts=float(now),
                    )
                    for row in shadow_rows:
                        logger.log("shadow_order", row)

                    for fill in fill_actions:
                        if str(fill.get("order_id") or "") == engine.open_order_id:
                            closed_id = engine.reconcile_order_closed(phase2_engine)
                            if closed_id:
                                execution_actions.append({**fill, "order_id": closed_id})
                                active_entry = None

                if engine.open_order_id and active_entry is not None:
                    current_open_id = engine.open_order_id
                    if engine.guard_toxic_flow(phase2_engine, p_now=p_now):
                        execution_actions.append(
                            {
                                "action": "cancel",
                                "order_id": current_open_id,
                                "reason": "TOXIC_FLOW",
                            }
                        )
                        active_entry = None
                    else:
                        active_book = ob_up if active_entry.direction == "UP" else ob_down
                        q_exec_active = q_exec(active_book, size=active_entry.size, side="buy")
                        if not engine.guard_ev_during_chase(
                            phase2_engine,
                            q_exec_size=q_exec_active,
                            limit_max=active_entry.limit_max,
                        ):
                            execution_actions.append(
                                {
                                    "action": "cancel",
                                    "order_id": current_open_id,
                                    "reason": "Q_EXEC_ABOVE_LIMIT_MAX",
                                    "q_exec": q_exec_active,
                                    "limit_max": active_entry.limit_max,
                                }
                            )
                            active_entry = None
                        else:
                            desired_price = _best_post_only_price(
                                snapshot=active_book,
                                tick_size=market.tick_size,
                                limit_max=active_entry.limit_max,
                            )
                            current_order = phase2_engine.get_order(engine.open_order_id) if engine.open_order_id else None
                            if current_order is not None and desired_price > current_order.price:
                                replace = engine.atomic_replace(
                                    phase2_engine,
                                    token_id=active_entry.token_id,
                                    new_price=desired_price,
                                    size=active_entry.size,
                                    limit_max=active_entry.limit_max,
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
                                    engine.confirm_open(phase2_engine)
                                elif replace.reason == "CANCEL_CONFIRM_TIMEOUT":
                                    active_entry = None

                if (
                    decision_action.startswith("ENTER_")
                    and decision_costs is not None
                    and engine.can_enter_new_position()
                ):
                    direction = decision_direction
                    token_id = market.up_token_id if direction == "UP" else market.down_token_id
                    active_book = ob_up if direction == "UP" else ob_down
                    ref = engine.freeze_toxic_reference(
                        direction=direction,
                        ref_price=p_now,
                        buffer_vol=signal_outcome.buffer_vol,
                    )
                    proposed = _best_post_only_price(
                        snapshot=active_book,
                        tick_size=market.tick_size,
                        limit_max=decision_costs.limit_max,
                    )
                    order_id = engine.place_entry_order(
                        phase2_engine,
                        token_id=token_id,
                        proposed_price=proposed,
                        size=decision_entry_size,
                        limit_max=decision_costs.limit_max,
                    )
                    confirmed = engine.confirm_open(phase2_engine) if order_id else False
                    if confirmed:
                        active_entry = ActiveEntryContext(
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

            if config.mode == "phase3" and decision_action.startswith("ENTER_"):
                if live_gateway is None or decision_costs is None:
                    execution_actions.append(
                        {
                            "action": "safe_mode",
                            "reason": "LIVE_GATEWAY_UNAVAILABLE",
                        }
                    )
                elif engine.can_enter_new_position():
                    direction = decision_direction
                    token_id = market.up_token_id if direction == "UP" else market.down_token_id
                    target_book = ob_up if direction == "UP" else ob_down
                    ref = engine.freeze_toxic_reference(
                        direction=direction,
                        ref_price=p_now,
                        buffer_vol=signal_outcome.buffer_vol,
                    )
                    proposed = _best_post_only_price(
                        snapshot=target_book,
                        tick_size=market.tick_size,
                        limit_max=decision_costs.limit_max,
                    )
                    order_id = engine.place_entry_order(
                        live_gateway,
                        token_id=token_id,
                        proposed_price=proposed,
                        size=decision_entry_size,
                        limit_max=decision_costs.limit_max,
                    )
                    confirmed = engine.confirm_open(live_gateway) if order_id else False
                    if confirmed:
                        active_entry = ActiveEntryContext(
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

            payload = {
                "timestamps": now,
                "decision_ts": now,
                "proxy_price_ts_used_for_sigma": now,
                "discovered_slug": market.slug,
                "conditionId": market.condition_id,
                "tokenIds": {"UP": market.up_token_id, "DOWN": market.down_token_id},
                "epoch_end": market.epoch_end_ts,
                "epoch_start": market.epoch_start_ts,
                "strike": strike,
                "strike_hint": market.strike_hint,
                "question": market.question,
                "P_now": p_now,
                "proxy_source": price_source,
                "proxy_error": price_error,
                "orderbook_source": orderbook_source,
                "sigma_1s": sigma.sigma_1s,
                "sigma_1m": sigma.sigma_1m,
                "sigma_used": sigma.sigma_used,
                "sigma_floor": config.sigma_floor,
                "m": m,
                "m_eff": m_eff,
                "Buffer_vol": signal_outcome.buffer_vol,
                "Buffer": signal_outcome.buffer,
                "delta_oracle": config.delta_oracle,
                "drawdown_from_high_5m": dd_bb.drawdown_from_high_5m,
                "bounce_from_low_5m": dd_bb.bounce_from_low_5m,
                "b": slope_b,
                "mu": signal_outcome.drift.mu,
                "mu_cap": signal_outcome.drift.mu_cap,
                "p_win_up": signal_outcome.p_win_up,
                "p_win": signal_outcome.p_win_directional,
                "Q_exec_size": decision_q_exec,
                **_costs_dict(decision_costs),
                "decision": decision_action,
                "decision_reason": decision_reason,
                "execution_actions": execution_actions,
                "execution_state": engine.state.value,
                "chase_count": engine.chase_count,
                "chase_ticks": engine.chase_ticks,
                "open_order_id": engine.open_order_id,
                "epoch_has_confirmed_entry": engine.epoch_has_confirmed_entry,
                "safe_mode_reason": engine.safe_mode_reason,
                "shadow_mode_enabled": bool(config.mode == "phase2" and (config.phase2_engine == "shadow_v23" or config.shadow_mode_enabled)),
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
            }

            logger.log("epoch", payload)
            reporter.ingest_tick(payload, ts=now)
            reporter.flush_closed_epochs(now_ts=now)
            strike_tracker.cleanup(now_ts=now)

            if once:
                break
            await asyncio.sleep(config.decision_interval_s)
    finally:
        shutdown_order_id = engine.open_order_id
        shutdown_cancelled = None
        shutdown_reason = "NO_OPEN_ORDER"
        shutdown_error = None

        if shutdown_order_id is not None:
            gateway = live_gateway if live_gateway is not None else phase2_engine
            if gateway is not None:
                try:
                    shutdown_cancelled, shutdown_reason = engine.graceful_close_open_order(gateway)
                except Exception as exc:  # noqa: BLE001 - shutdown should not crash
                    shutdown_cancelled = False
                    shutdown_reason = "SHUTDOWN_CANCEL_EXCEPTION"
                    shutdown_error = str(exc)
            else:
                shutdown_cancelled = False
                shutdown_reason = "NO_GATEWAY_FOR_OPEN_ORDER"

        logger.log(
            "shutdown",
            {
                "mode": config.mode,
                "open_order_id_before_shutdown": shutdown_order_id,
                "shutdown_cancelled": shutdown_cancelled,
                "shutdown_reason": shutdown_reason,
                "shutdown_error": shutdown_error,
            },
        )
        reporter.flush_on_shutdown(now_ts=int(time.time()))
        await proxy.stop()


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Polymarket BTC 15m momentum bot")
    parser.add_argument("--mode", choices=["phase1", "phase2", "phase3"], default=None)
    parser.add_argument("--once", action="store_true")
    return parser.parse_args()


async def run_with_restarts(config: BotConfig, once: bool) -> None:
    if once:
        await run_bot(config=config, once=True)
        return

    crash_logger = JsonlLogger(config.log_path)
    backoff_s = 1.0
    while True:
        try:
            await run_bot(config=config, once=False)
            return
        except Exception as exc:  # noqa: BLE001 - keep process alive on unexpected errors
            crash_logger.log(
                "runtime_crash",
                {
                    "error": str(exc),
                    "restart_in_s": backoff_s,
                },
            )
            await asyncio.sleep(backoff_s)
            backoff_s = min(backoff_s * 2.0, 30.0)


def main() -> None:
    args = parse_args()
    config = BotConfig.from_env()
    if args.mode:
        config = BotConfig(**{**asdict(config), "mode": args.mode})
    asyncio.run(run_with_restarts(config=config, once=args.once))


if __name__ == "__main__":
    main()
