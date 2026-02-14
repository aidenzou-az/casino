from __future__ import annotations

import time
import math
from collections import Counter
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Protocol

from .logger import JsonlLogger
from .pnl import PnLTracker


def _utc_day(ts: int) -> str:
    return datetime.fromtimestamp(ts, tz=UTC).strftime("%Y-%m-%d")


def _to_number(value: Any) -> float | None:
    if value is None:
        return None
    try:
        v = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(v):
        return None
    return v


def _ratio(n: int, d: int) -> float | None:
    if d <= 0:
        return None
    return n / d


def _pctile(values: list[float], p: float) -> float | None:
    if not values:
        return None
    vv = sorted(values)
    if len(vv) == 1:
        return vv[0]
    pos = max(0.0, min(1.0, p / 100.0)) * (len(vv) - 1)
    lo = int(math.floor(pos))
    hi = int(math.ceil(pos))
    if lo == hi:
        return vv[lo]
    w = pos - lo
    return vv[lo] * (1.0 - w) + vv[hi] * w


@dataclass
class RunningAverage:
    total: float = 0.0
    count: int = 0

    def add(self, value: Any) -> None:
        v = _to_number(value)
        if v is None:
            return
        self.total += v
        self.count += 1

    def value(self) -> float | None:
        if self.count == 0:
            return None
        return self.total / self.count


@dataclass
class EpochStats:
    epoch_end: int
    epoch_start: int | None = None
    discovered_slug: str | None = None
    condition_id: str | None = None
    token_ids: dict[str, Any] | None = None

    ticks: int = 0
    first_ts: int | None = None
    last_ts: int | None = None

    decision_counts: Counter[str] = field(default_factory=Counter)
    reason_counts: Counter[str] = field(default_factory=Counter)
    blocker_reason_counts: Counter[str] = field(default_factory=Counter)
    action_counts: Counter[str] = field(default_factory=Counter)

    sigma_used_avg: RunningAverage = field(default_factory=RunningAverage)
    spread_avg: RunningAverage = field(default_factory=RunningAverage)
    q_exec_avg: RunningAverage = field(default_factory=RunningAverage)
    limit_max_avg: RunningAverage = field(default_factory=RunningAverage)
    risk_usdc_avg: RunningAverage = field(default_factory=RunningAverage)
    shares_final_avg: RunningAverage = field(default_factory=RunningAverage)
    edge_bucket_counts: Counter[str] = field(default_factory=Counter)
    sizer_reason_counts: Counter[str] = field(default_factory=Counter)
    maker_place_count: int = 0
    maker_fill_count: int = 0
    taker_place_count: int = 0
    taker_fill_count: int = 0
    sim_latency_ms_avg: RunningAverage = field(default_factory=RunningAverage)
    sim_latency_samples_ms: list[float] = field(default_factory=list)
    slippage_cost_usdc_avg: RunningAverage = field(default_factory=RunningAverage)
    order_expired_count: int = 0
    pnl_gross_usdc: float = 0.0
    pnl_net_usdc: float = 0.0
    drop_total: int = 0
    drop_streak_current: int = 0
    max_consecutive_drop: int = 0
    timeout_count: int = 0
    queue_depth_after_samples: list[float] = field(default_factory=list)
    consume_latency_samples_ms: list[float] = field(default_factory=list)
    staleness_samples_ms: list[float] = field(default_factory=list)

    def ingest(self, payload: dict[str, Any], ts: int) -> None:
        self.ticks += 1
        self.first_ts = ts if self.first_ts is None else min(self.first_ts, ts)
        self.last_ts = ts if self.last_ts is None else max(self.last_ts, ts)

        self.discovered_slug = str(payload.get("discovered_slug") or self.discovered_slug)
        self.condition_id = str(payload.get("conditionId") or self.condition_id)
        token_ids = payload.get("tokenIds")
        if isinstance(token_ids, dict):
            self.token_ids = token_ids

        if self.epoch_start is None:
            epoch_start = payload.get("epoch_start")
            if isinstance(epoch_start, int):
                self.epoch_start = epoch_start

        decision = str(payload.get("decision", "UNKNOWN"))
        self.decision_counts[decision] += 1
        reason = str(payload.get("decision_reason") or payload.get("reason") or "UNKNOWN")
        self.reason_counts[reason] += 1
        if decision in {"ABORT", "NO_TRADE_ZONE", "SAFE_MODE"}:
            self.blocker_reason_counts[reason] += 1

        for action in payload.get("execution_actions", []):
            if not isinstance(action, dict):
                continue
            action_name = str(action.get("action", "UNKNOWN"))
            self.action_counts[action_name] += 1
            maker = bool(action.get("maker", True))
            if action_name == "place":
                if maker:
                    self.maker_place_count += 1
                else:
                    self.taker_place_count += 1
            elif action_name == "fill":
                if maker:
                    self.maker_fill_count += 1
                else:
                    self.taker_fill_count += 1
                self.sim_latency_ms_avg.add(action.get("sim_latency_ms"))
                latency = _to_number(action.get("sim_latency_ms"))
                if latency is not None:
                    self.sim_latency_samples_ms.append(latency)
                self.slippage_cost_usdc_avg.add(action.get("slippage_cost_usdc"))
                pnl_gross = _to_number(action.get("pnl_gross_usdc"))
                pnl_net = _to_number(action.get("pnl_net_usdc"))
                if pnl_gross is not None:
                    self.pnl_gross_usdc += pnl_gross
                if pnl_net is not None:
                    self.pnl_net_usdc += pnl_net
            elif action_name == "expired":
                self.order_expired_count += 1

        self.sigma_used_avg.add(payload.get("sigma_used"))
        self.spread_avg.add(payload.get("Spread"))
        self.q_exec_avg.add(payload.get("Q_exec_size"))
        self.limit_max_avg.add(payload.get("Limit_max"))
        self.risk_usdc_avg.add(payload.get("risk_usdc"))
        self.shares_final_avg.add(payload.get("shares_final"))
        qd = _to_number(payload.get("queue_depth_after"))
        if qd is not None:
            self.queue_depth_after_samples.append(qd)
        consume_ms = _to_number(payload.get("consume_latency_ms"))
        if consume_ms is not None:
            self.consume_latency_samples_ms.append(consume_ms)
        staleness_ms = _to_number(payload.get("staleness_ms"))
        if staleness_ms is not None:
            self.staleness_samples_ms.append(staleness_ms)
        dropped = int(payload.get("dropped_oldest_this_tick") or 0)
        if dropped > 0:
            self.drop_total += dropped
            self.drop_streak_current += 1
            if self.drop_streak_current > self.max_consecutive_drop:
                self.max_consecutive_drop = self.drop_streak_current
        else:
            self.drop_streak_current = 0
        if bool(payload.get("timed_out")):
            self.timeout_count += 1

        edge_bucket = payload.get("edge_bucket")
        if isinstance(edge_bucket, str) and edge_bucket:
            self.edge_bucket_counts[edge_bucket] += 1

        sizer_reason = payload.get("sizer_reason")
        if isinstance(sizer_reason, str) and sizer_reason:
            self.sizer_reason_counts[sizer_reason] += 1

    def as_report(self, now_ts: int, closed: bool) -> dict[str, Any]:
        coverage_seconds = None
        coverage_pct = None
        if self.first_ts is not None and self.last_ts is not None:
            coverage_seconds = max(0, self.last_ts - self.first_ts + 1)
        if self.epoch_start is not None:
            epoch_len = max(1, self.epoch_end - self.epoch_start)
            if coverage_seconds is None:
                coverage_seconds = 0
            coverage_pct = min(100.0, (coverage_seconds / epoch_len) * 100.0)

        return {
            "period": "epoch",
            "closed": closed,
            "closed_at": now_ts,
            "epoch_end": self.epoch_end,
            "epoch_start": self.epoch_start,
            "discovered_slug": self.discovered_slug,
            "conditionId": self.condition_id,
            "tokenIds": self.token_ids,
            "ticks": self.ticks,
            "first_ts": self.first_ts,
            "last_ts": self.last_ts,
            "coverage_seconds": coverage_seconds,
            "coverage_pct": coverage_pct,
            "decision_counts": dict(self.decision_counts),
            "reason_counts": dict(self.reason_counts),
            "blocker_reason_counts": dict(self.blocker_reason_counts),
            "action_counts": dict(self.action_counts),
            "entries": self.decision_counts.get("ENTER_UP", 0) + self.decision_counts.get("ENTER_DOWN", 0),
            "fills": self.action_counts.get("fill", 0),
            "cancels": self.action_counts.get("cancel", 0),
            "replaces": self.action_counts.get("replace", 0),
            "safe_mode_events": self.decision_counts.get("SAFE_MODE", 0),
            "avg_sigma_used": self.sigma_used_avg.value(),
            "avg_spread": self.spread_avg.value(),
            "avg_q_exec": self.q_exec_avg.value(),
            "avg_limit_max": self.limit_max_avg.value(),
            "avg_risk_usdc": self.risk_usdc_avg.value(),
            "avg_shares_final": self.shares_final_avg.value(),
            "edge_bucket_counts": dict(self.edge_bucket_counts),
            "sizer_reason_counts": dict(self.sizer_reason_counts),
            "fill_rate_maker": _ratio(self.maker_fill_count, self.maker_place_count),
            "fill_rate_taker": _ratio(self.taker_fill_count, self.taker_place_count),
            "avg_sim_latency_ms": self.sim_latency_ms_avg.value(),
            "p95_sim_latency_ms": _pctile(self.sim_latency_samples_ms, 95.0),
            "avg_slippage_cost_usdc": self.slippage_cost_usdc_avg.value(),
            "order_expired_count": self.order_expired_count,
            "pnl_gross_usdc": self.pnl_gross_usdc,
            "pnl_net_usdc": self.pnl_net_usdc,
            "drop_total": self.drop_total,
            "drop_rate": _ratio(self.drop_total, self.ticks),
            "max_consecutive_drop": self.max_consecutive_drop,
            "queue_depth_p95": _pctile(self.queue_depth_after_samples, 95.0),
            "consume_latency_p95": _pctile(self.consume_latency_samples_ms, 95.0),
            "staleness_p95_ms": _pctile(self.staleness_samples_ms, 95.0),
            "timeout_count": self.timeout_count,
            "comparability_degraded": bool(self.drop_total > 0 or self.timeout_count > 0),
        }


@dataclass
class DayStats:
    day: str
    ticks: int = 0
    first_ts: int | None = None
    last_ts: int | None = None

    decision_counts: Counter[str] = field(default_factory=Counter)
    reason_counts: Counter[str] = field(default_factory=Counter)
    blocker_reason_counts: Counter[str] = field(default_factory=Counter)
    action_counts: Counter[str] = field(default_factory=Counter)
    epoch_ends_seen: set[int] = field(default_factory=set)
    slugs_seen: set[str] = field(default_factory=set)
    drop_total: int = 0
    timeout_count: int = 0

    def ingest(self, payload: dict[str, Any], ts: int) -> None:
        self.ticks += 1
        self.first_ts = ts if self.first_ts is None else min(self.first_ts, ts)
        self.last_ts = ts if self.last_ts is None else max(self.last_ts, ts)

        decision = str(payload.get("decision", "UNKNOWN"))
        self.decision_counts[decision] += 1
        reason = str(payload.get("decision_reason") or payload.get("reason") or "UNKNOWN")
        self.reason_counts[reason] += 1
        if decision in {"ABORT", "NO_TRADE_ZONE", "SAFE_MODE"}:
            self.blocker_reason_counts[reason] += 1

        epoch_end = payload.get("epoch_end")
        if isinstance(epoch_end, int):
            self.epoch_ends_seen.add(epoch_end)

        slug = payload.get("discovered_slug")
        if isinstance(slug, str) and slug:
            self.slugs_seen.add(slug)

        for action in payload.get("execution_actions", []):
            if not isinstance(action, dict):
                continue
            action_name = str(action.get("action", "UNKNOWN"))
            self.action_counts[action_name] += 1
        self.drop_total += int(payload.get("dropped_oldest_this_tick") or 0)
        if bool(payload.get("timed_out")):
            self.timeout_count += 1

    def as_report(self, now_ts: int, closed: bool) -> dict[str, Any]:
        return {
            "period": "day",
            "closed": closed,
            "closed_at": now_ts,
            "day": self.day,
            "ticks": self.ticks,
            "first_ts": self.first_ts,
            "last_ts": self.last_ts,
            "epochs_seen": len(self.epoch_ends_seen),
            "decision_counts": dict(self.decision_counts),
            "reason_counts": dict(self.reason_counts),
            "blocker_reason_counts": dict(self.blocker_reason_counts),
            "action_counts": dict(self.action_counts),
            "entries": self.decision_counts.get("ENTER_UP", 0) + self.decision_counts.get("ENTER_DOWN", 0),
            "fills": self.action_counts.get("fill", 0),
            "cancels": self.action_counts.get("cancel", 0),
            "replaces": self.action_counts.get("replace", 0),
            "safe_mode_events": self.decision_counts.get("SAFE_MODE", 0),
            "slugs_seen": sorted(self.slugs_seen),
            "drop_total": self.drop_total,
            "drop_rate": _ratio(self.drop_total, self.ticks),
            "timeout_count": self.timeout_count,
            "comparability_degraded": bool(self.drop_total > 0 or self.timeout_count > 0),
        }


class ReportGenerator:
    def __init__(self, logger: JsonlLogger, sink: "ReportSink | None" = None) -> None:
        self.logger = logger
        self.sink = sink
        self._epoch_stats: dict[int, EpochStats] = {}
        self._day_stats: DayStats | None = None
        self._pnl_tracker = PnLTracker()

    def ingest_tick(self, payload: dict[str, Any], ts: int | None = None) -> None:
        now_ts = int(time.time()) if ts is None else int(ts)
        self._pnl_tracker.ingest_tick(payload, now_ts)

        day_key = _utc_day(now_ts)
        if self._day_stats is None:
            self._day_stats = DayStats(day=day_key)
        elif self._day_stats.day != day_key:
            self._pnl_tracker.settle_until(now_ts)
            self._emit_day_report(self._day_stats, now_ts=now_ts, closed=True)
            self._emit_day_pnl_report(self._day_stats.day, now_ts=now_ts, closed=True)
            self._day_stats = DayStats(day=day_key)

        self._day_stats.ingest(payload, now_ts)

        epoch_end = payload.get("epoch_end")
        if isinstance(epoch_end, int):
            stat = self._epoch_stats.get(epoch_end)
            if stat is None:
                stat = EpochStats(epoch_end=epoch_end)
                self._epoch_stats[epoch_end] = stat
            stat.ingest(payload, now_ts)

    def flush_closed_epochs(self, now_ts: int | None = None) -> None:
        now = int(time.time()) if now_ts is None else int(now_ts)
        to_flush = [epoch_end for epoch_end in self._epoch_stats if epoch_end <= now]
        for epoch_end in sorted(to_flush):
            self._pnl_tracker.settle_epoch(epoch_end, settle_ts=now)
            stat = self._epoch_stats.pop(epoch_end)
            self._emit("epoch_report", stat.as_report(now_ts=now, closed=True))

    def flush_on_shutdown(self, now_ts: int | None = None) -> None:
        now = int(time.time()) if now_ts is None else int(now_ts)
        self._pnl_tracker.settle_until(now)

        for epoch_end in sorted(self._epoch_stats):
            stat = self._epoch_stats[epoch_end]
            closed = epoch_end <= now
            self._emit("epoch_report", stat.as_report(now_ts=now, closed=closed))
        self._epoch_stats.clear()

        if self._day_stats is not None:
            self._emit_day_report(self._day_stats, now_ts=now, closed=False)
            self._emit_day_pnl_report(self._day_stats.day, now_ts=now, closed=False)
            self._day_stats = None

    def _emit_day_report(self, stat: DayStats, now_ts: int, closed: bool) -> None:
        self._emit("daily_report", stat.as_report(now_ts=now_ts, closed=closed))

    def _emit_day_pnl_report(self, day: str, now_ts: int, closed: bool) -> None:
        payload = self._pnl_tracker.day_report(day, now_ts=now_ts, closed=closed)
        self._emit("daily_pnl_report", payload)

    def _emit(self, event_type: str, payload: dict[str, Any]) -> None:
        self.logger.log(event_type, payload)
        if self.sink is None:
            return
        self.sink.publish(event_type, payload)


class ReportSink(Protocol):
    def publish(self, event_type: str, payload: dict[str, Any]) -> None:
        ...
