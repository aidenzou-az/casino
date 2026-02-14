from __future__ import annotations

import json
import math
from datetime import UTC, datetime
from typing import Any
from urllib.request import Request, urlopen

from .reporting import ReportSink


def build_slack_payload(event_type: str, payload: dict[str, Any]) -> dict[str, Any]:
    if event_type == "epoch_report":
        return _build_epoch_payload(payload)
    if event_type == "daily_report":
        return _build_daily_payload(payload)
    if event_type == "daily_pnl_report":
        return _build_daily_pnl_payload(payload)
    return {
        "text": f"Bot Report: {event_type}",
        "blocks": [
            {
                "type": "section",
                "text": {"type": "mrkdwn", "text": f"*Bot Report*\nType: `{event_type}`"},
            }
        ],
    }


class SlackWebhookSink(ReportSink):
    def __init__(self, webhook_url: str, enabled: bool = True, timeout_s: float = 3.0) -> None:
        self.webhook_url = webhook_url
        self.enabled = enabled and bool(webhook_url)
        self.timeout_s = timeout_s

    def publish(self, event_type: str, payload: dict[str, Any]) -> None:
        if not self.enabled:
            return
        # Daily reports are only pushed at end-of-day close.
        if event_type in {"daily_report", "daily_pnl_report"} and not bool(payload.get("closed")):
            return
        message = build_slack_payload(event_type, payload)
        raw = json.dumps(message, ensure_ascii=False).encode("utf-8")
        req = Request(
            self.webhook_url,
            data=raw,
            headers={"Content-Type": "application/json; charset=utf-8"},
            method="POST",
        )
        try:
            with urlopen(req, timeout=self.timeout_s):  # nosec B310 - user-supplied trusted webhook endpoint
                pass
        except Exception:
            # Report delivery should never crash trading loop.
            return


def _build_epoch_payload(payload: dict[str, Any]) -> dict[str, Any]:
    slug = str(payload.get("discovered_slug") or "unknown")
    epoch_end = _fmt_ts(payload.get("epoch_end"))
    closed = "已收盘" if payload.get("closed") else "运行中快照"

    ticks = int(payload.get("ticks") or 0)
    entries = int(payload.get("entries") or 0)
    fills = int(payload.get("fills") or 0)
    cancels = int(payload.get("cancels") or 0)
    replaces = int(payload.get("replaces") or 0)
    safe_modes = int(payload.get("safe_mode_events") or 0)

    decision_counts = _normalize_counts(payload.get("decision_counts"))
    action_counts = _normalize_counts(payload.get("action_counts"))
    blocker_counts = _normalize_counts(payload.get("blocker_reason_counts"))

    no_trade = decision_counts.get("NO_TRADE_ZONE", 0)
    aborts = decision_counts.get("ABORT", 0)
    safe_decisions = decision_counts.get("SAFE_MODE", 0)

    p_no_trade = _pct(no_trade, ticks)
    p_abort = _pct(aborts, ticks)
    p_safe = _pct(safe_decisions, ticks)

    avg_spread = _fmt_float(payload.get("avg_spread"), 4)
    avg_q_exec = _fmt_exec(payload.get("avg_q_exec"))
    avg_limit = _fmt_float(payload.get("avg_limit_max"), 4)
    avg_sigma = _fmt_float(payload.get("avg_sigma_used"), 6)
    avg_risk_usdc = _fmt_float(payload.get("avg_risk_usdc"), 2)
    avg_shares_final = _fmt_float(payload.get("avg_shares_final"), 4)
    edge_bucket_counts = _normalize_counts(payload.get("edge_bucket_counts"))
    sizer_reason_counts = _normalize_counts(payload.get("sizer_reason_counts"))
    fill_rate_maker = _fmt_float(payload.get("fill_rate_maker"), 3)
    fill_rate_taker = _fmt_float(payload.get("fill_rate_taker"), 3)
    avg_sim_latency_ms = _fmt_float(payload.get("avg_sim_latency_ms"), 2)
    p95_sim_latency_ms = _fmt_float(payload.get("p95_sim_latency_ms"), 2)
    avg_slippage_cost = _fmt_float(payload.get("avg_slippage_cost_usdc"), 4)
    order_expired_count = int(payload.get("order_expired_count") or 0)
    pnl_gross_usdc = _fmt_float(payload.get("pnl_gross_usdc"), 4)
    pnl_net_usdc = _fmt_float(payload.get("pnl_net_usdc"), 4)
    drop_total = int(payload.get("drop_total") or 0)
    drop_rate = _pct(drop_total, ticks)
    max_consecutive_drop = int(payload.get("max_consecutive_drop") or 0)
    queue_depth_p95 = _fmt_float(payload.get("queue_depth_p95"), 3)
    consume_latency_p95 = _fmt_float(payload.get("consume_latency_p95"), 2)
    staleness_p95_ms = _fmt_float(payload.get("staleness_p95_ms"), 2)
    timeout_count = int(payload.get("timeout_count") or 0)
    comparability_degraded = bool(payload.get("comparability_degraded"))

    coverage_line = _coverage_line(payload)
    top_blockers = _top_counts(blocker_counts, 3)
    top_blockers_text = _join_top_counts(top_blockers)

    conclusion = _epoch_conclusion(
        entries=entries,
        fills=fills,
        p_no_trade=p_no_trade,
        p_abort=p_abort,
        p_safe=p_safe,
        top_blockers=top_blockers_text,
    )
    suggestions = _epoch_suggestions(payload, decision_counts, blocker_counts)

    blocks = [
        {"type": "header", "text": {"type": "plain_text", "text": "BTC 15m Epoch 报告", "emoji": True}},
        {
            "type": "section",
            "text": {
                "type": "mrkdwn",
                "text": (
                    f"*结论*\n{conclusion}\n\n"
                    f"*市场* `{slug}`\n"
                    f"*Epoch End (UTC)* `{epoch_end}`\n"
                    f"*状态* {closed}\n"
                    f"*采样覆盖* {coverage_line}"
                ),
            },
        },
        {
            "type": "section",
            "fields": [
                {"type": "mrkdwn", "text": f"*Ticks*\n{ticks}"},
                {"type": "mrkdwn", "text": f"*进场信号*\n{entries}"},
                {"type": "mrkdwn", "text": f"*成交(fill)*\n{fills}"},
                {"type": "mrkdwn", "text": f"*撤单(cancel)*\n{cancels}"},
                {"type": "mrkdwn", "text": f"*替换(replace)*\n{replaces}"},
                {"type": "mrkdwn", "text": f"*SAFE_MODE 次数*\n{safe_modes}"},
            ],
        },
        {
            "type": "section",
            "text": {
                "type": "mrkdwn",
                "text": (
                    "*阻塞占比*\n"
                    f"NO_TRADE_ZONE: `{no_trade}/{ticks}` ({p_no_trade})\n"
                    f"ABORT: `{aborts}/{ticks}` ({p_abort})\n"
                    f"SAFE_MODE: `{safe_decisions}/{ticks}` ({p_safe})\n"
                    f"Top阻塞原因: `{top_blockers_text}`"
                ),
            },
        },
        {
            "type": "section",
            "text": {
                "type": "mrkdwn",
                "text": (
                    "*执行与模型均值*\n"
                    f"Spread: `{avg_spread}` | Q_exec: `{avg_q_exec}` | Limit_max: `{avg_limit}` | sigma_used: `{avg_sigma}`"
                ),
            },
        },
        {
            "type": "section",
            "text": {
                "type": "mrkdwn",
                "text": (
                    "*仓位层摘要*\n"
                    f"avg risk_usdc: `{avg_risk_usdc}` | avg shares: `{avg_shares_final}`\n"
                    f"edge buckets: `{_join_top_counts(_top_counts(edge_bucket_counts, 3))}`\n"
                    f"sizer reasons: `{_join_top_counts(_top_counts(sizer_reason_counts, 3))}`\n"
                    f"shadow fill_rate maker/taker: `{fill_rate_maker}` / `{fill_rate_taker}` | "
                    f"latency avg/p95(ms): `{avg_sim_latency_ms}` / `{p95_sim_latency_ms}`\n"
                    f"avg slippage_cost_usdc: `{avg_slippage_cost}` | expired: `{order_expired_count}` | "
                    f"pnl gross/net: `{pnl_gross_usdc}` / `{pnl_net_usdc}`"
                ),
            },
        },
        {
            "type": "section",
            "text": {
                "type": "mrkdwn",
                "text": (
                    "*消费与可比性*\n"
                    f"drop_total/rate: `{drop_total}` / `{drop_rate}` | max_consecutive_drop: `{max_consecutive_drop}`\n"
                    f"queue_depth_p95: `{queue_depth_p95}` | consume_latency_p95(ms): `{consume_latency_p95}` | "
                    f"staleness_p95(ms): `{staleness_p95_ms}`\n"
                    f"timeout_count: `{timeout_count}` | comparability_degraded: `{comparability_degraded}`"
                ),
            },
        },
        {
            "type": "section",
            "text": {
                "type": "mrkdwn",
                "text": (
                    f"*决策分布* `{_join_top_counts(_top_counts(decision_counts, 8))}`\n"
                    f"*动作分布* `{_join_top_counts(_top_counts(action_counts, 8))}`\n"
                    f"*建议* {suggestions}"
                ),
            },
        },
    ]
    return {
        "text": f"Epoch {slug}: {conclusion}",
        "blocks": blocks,
    }


def _build_daily_payload(payload: dict[str, Any]) -> dict[str, Any]:
    day = str(payload.get("day") or "unknown")
    closed = "日终" if payload.get("closed") else "运行中快照"

    ticks = int(payload.get("ticks") or 0)
    epochs_seen = int(payload.get("epochs_seen") or 0)
    entries = int(payload.get("entries") or 0)
    fills = int(payload.get("fills") or 0)
    cancels = int(payload.get("cancels") or 0)
    replaces = int(payload.get("replaces") or 0)
    safe_modes = int(payload.get("safe_mode_events") or 0)

    decision_counts = _normalize_counts(payload.get("decision_counts"))
    blocker_counts = _normalize_counts(payload.get("blocker_reason_counts"))
    no_trade = decision_counts.get("NO_TRADE_ZONE", 0)
    aborts = decision_counts.get("ABORT", 0)

    p_no_trade = _pct(no_trade, ticks)
    p_abort = _pct(aborts, ticks)

    top_blockers = _join_top_counts(_top_counts(blocker_counts, 3))
    conclusion = _daily_conclusion(entries=entries, fills=fills, p_no_trade=p_no_trade, p_abort=p_abort, top_blockers=top_blockers)

    suggestions = _daily_suggestions(payload, decision_counts, blocker_counts)

    blocks = [
        {"type": "header", "text": {"type": "plain_text", "text": "BTC Daily 报告", "emoji": True}},
        {
            "type": "section",
            "text": {
                "type": "mrkdwn",
                "text": (
                    f"*结论*\n{conclusion}\n\n"
                    f"*日期(UTC)* `{day}`\n"
                    f"*状态* {closed}\n"
                    f"*采样 ticks* `{ticks}` | *覆盖 epoch* `{epochs_seen}`"
                ),
            },
        },
        {
            "type": "section",
            "fields": [
                {"type": "mrkdwn", "text": f"*进场信号*\n{entries}"},
                {"type": "mrkdwn", "text": f"*成交(fill)*\n{fills}"},
                {"type": "mrkdwn", "text": f"*撤单(cancel)*\n{cancels}"},
                {"type": "mrkdwn", "text": f"*替换(replace)*\n{replaces}"},
                {"type": "mrkdwn", "text": f"*SAFE_MODE 次数*\n{safe_modes}"},
            ],
        },
        {
            "type": "section",
            "text": {
                "type": "mrkdwn",
                "text": (
                    "*阻塞占比*\n"
                    f"NO_TRADE_ZONE: `{no_trade}/{ticks}` ({p_no_trade})\n"
                    f"ABORT: `{aborts}/{ticks}` ({p_abort})\n"
                    f"Top阻塞原因: `{top_blockers}`"
                ),
            },
        },
        {
            "type": "section",
            "text": {
                "type": "mrkdwn",
                "text": (
                    f"*决策分布* `{_join_top_counts(_top_counts(decision_counts, 8))}`\n"
                    f"*建议* {suggestions}"
                ),
            },
        },
    ]

    return {"text": f"Daily {day}: {conclusion}", "blocks": blocks}


def _build_daily_pnl_payload(payload: dict[str, Any]) -> dict[str, Any]:
    day = str(payload.get("day") or "unknown")
    closed = "日终" if payload.get("closed") else "运行中快照"

    settled_fills = int(payload.get("settled_fills") or 0)
    wins = int(payload.get("wins") or 0)
    losses = int(payload.get("losses") or 0)
    pushes = int(payload.get("pushes") or 0)
    unresolved = int(payload.get("unresolved_fills") or 0)

    win_rate = _pct(wins, settled_fills)
    gross_cost = _fmt_float(payload.get("gross_cost"), 4)
    payout = _fmt_float(payload.get("payout"), 4)
    fee_cost = _fmt_float(payload.get("fee_cost"), 4)
    realized_pnl = _fmt_float(payload.get("realized_pnl"), 4)
    roi = _fmt_float(payload.get("roi_on_cost"), 4)
    unresolved_cost = _fmt_float(payload.get("unresolved_cost"), 4)

    pnl_value = payload.get("realized_pnl")
    try:
        pnl_float = float(pnl_value)
    except (TypeError, ValueError):
        pnl_float = 0.0
    verdict = "盈利" if pnl_float > 0 else ("亏损" if pnl_float < 0 else "盈亏平")

    blocks = [
        {"type": "header", "text": {"type": "plain_text", "text": "BTC Daily 收益报告", "emoji": True}},
        {
            "type": "section",
            "text": {
                "type": "mrkdwn",
                "text": (
                    f"*结论*\n今日已结算收益为 *{realized_pnl}*（{verdict}），"
                    f"ROI={roi}。\n\n"
                    f"*日期(UTC)* `{day}`\n"
                    f"*状态* {closed}"
                ),
            },
        },
        {
            "type": "section",
            "fields": [
                {"type": "mrkdwn", "text": f"*已结算 fills*\n{settled_fills}"},
                {"type": "mrkdwn", "text": f"*胜/负/平*\n{wins}/{losses}/{pushes}"},
                {"type": "mrkdwn", "text": f"*胜率*\n{win_rate}"},
                {"type": "mrkdwn", "text": f"*未结算 fills*\n{unresolved}"},
            ],
        },
        {
            "type": "section",
            "text": {
                "type": "mrkdwn",
                "text": (
                    "*现金流拆解*\n"
                    f"投入成本: `{gross_cost}`\n"
                    f"到期兑付: `{payout}`\n"
                    f"估算费用: `{fee_cost}`\n"
                    f"已实现PnL: `{realized_pnl}`\n"
                    f"未结算成本敞口: `{unresolved_cost}`"
                ),
            },
        },
    ]

    return {
        "text": f"Daily PnL {day}: realized={realized_pnl}, roi={roi}",
        "blocks": blocks,
    }


def _coverage_line(payload: dict[str, Any]) -> str:
    first_ts = payload.get("first_ts")
    last_ts = payload.get("last_ts")
    pct = payload.get("coverage_pct")

    if first_ts is None or last_ts is None:
        return "-"

    first_fmt = _fmt_ts(first_ts)
    last_fmt = _fmt_ts(last_ts)
    pct_fmt = _fmt_float(pct, 1)
    return f"{first_fmt} ~ {last_fmt} (覆盖 {pct_fmt}%)"


def _epoch_conclusion(
    *,
    entries: int,
    fills: int,
    p_no_trade: str,
    p_abort: str,
    p_safe: str,
    top_blockers: str,
) -> str:
    if entries == 0:
        return f"本轮未交易；主要阻塞为 NO_TRADE_ZONE({p_no_trade}) 和 ABORT({p_abort})，Top原因: {top_blockers}。"
    if fills == 0:
        return f"本轮有入场信号但未成交；SAFE_MODE占比 {p_safe}，Top阻塞原因: {top_blockers}。"
    return f"本轮产生交易并有成交；阻塞仍存在（NO_TRADE_ZONE {p_no_trade}, ABORT {p_abort}）。"


def _daily_conclusion(*, entries: int, fills: int, p_no_trade: str, p_abort: str, top_blockers: str) -> str:
    if entries == 0:
        return f"今日无交易；主要阻塞 NO_TRADE_ZONE({p_no_trade}) / ABORT({p_abort})，Top原因: {top_blockers}。"
    if fills == 0:
        return f"今日有信号但无成交；主要阻塞原因: {top_blockers}。"
    return f"今日有交易并发生成交；仍需关注阻塞原因: {top_blockers}。"


def _epoch_suggestions(payload: dict[str, Any], decision_counts: dict[str, int], blocker_counts: dict[str, int]) -> str:
    suggestions: list[str] = []
    ticks = int(payload.get("ticks") or 0)

    if ticks > 0:
        abort_ratio = decision_counts.get("ABORT", 0) / ticks
        no_trade_ratio = decision_counts.get("NO_TRADE_ZONE", 0) / ticks
        if abort_ratio >= 0.3:
            suggestions.append("ABORT偏高，检查 Q_exec 与 Limit_max；若频繁深度不足，优先下调 BOT_TRADE_SIZE")
        if no_trade_ratio >= 0.5:
            suggestions.append("NO_TRADE_ZONE偏高，先累计更多epoch再评估 delta_oracle / k / sigma_floor")

    top_reason = _top_counts(blocker_counts, 1)
    if top_reason:
        reason, _ = top_reason[0]
        if reason == "NO_DEPTH_FOR_SIZE":
            suggestions.append("当前size在盘口深度不足，建议降低 BOT_TRADE_SIZE")
        if reason == "Q_EXEC_ABOVE_LIMIT_MAX":
            suggestions.append("执行价经常高于EV上限，关注流动性时段并适度降低size")

    if not suggestions:
        suggestions.append("结构正常，继续观察 3-5 个 epoch 后再调参数")
    return "；".join(suggestions[:2])


def _daily_suggestions(payload: dict[str, Any], decision_counts: dict[str, int], blocker_counts: dict[str, int]) -> str:
    suggestions: list[str] = []
    ticks = int(payload.get("ticks") or 0)

    if ticks > 0:
        abort_ratio = decision_counts.get("ABORT", 0) / ticks
        no_trade_ratio = decision_counts.get("NO_TRADE_ZONE", 0) / ticks
        if abort_ratio >= 0.3:
            suggestions.append("明天先下调 BOT_TRADE_SIZE 或选择流动性更好的时段")
        if no_trade_ratio >= 0.5:
            suggestions.append("先做参数校准（delta_oracle / k / sigma_floor），避免长期被 buffer 锁住")

    top_reason = _top_counts(blocker_counts, 1)
    if top_reason and top_reason[0][0] == "PROXY_UNAVAILABLE":
        suggestions.append("检查 RTDS 连通性，避免价格源缺失导致 SAFE_MODE")

    if not suggestions:
        suggestions.append("策略运行平稳，可在保持风控前提下小步扩展样本")
    return "；".join(suggestions[:2])


def _normalize_counts(raw: Any) -> dict[str, int]:
    if not isinstance(raw, dict):
        return {}
    out: dict[str, int] = {}
    for k, v in raw.items():
        try:
            out[str(k)] = int(v)
        except (TypeError, ValueError):
            continue
    return out


def _top_counts(raw: dict[str, int], n: int) -> list[tuple[str, int]]:
    if not raw:
        return []
    return sorted(raw.items(), key=lambda x: (-x[1], x[0]))[:n]


def _join_top_counts(items: list[tuple[str, int]]) -> str:
    if not items:
        return "-"
    return ", ".join(f"{k}:{v}" for k, v in items)


def _pct(n: int, d: int) -> str:
    if d <= 0:
        return "0.0%"
    return f"{(n / d) * 100.0:.1f}%"


def _fmt_ts(value: Any) -> str:
    try:
        ts = int(value)
    except (TypeError, ValueError):
        return "-"
    return datetime.fromtimestamp(ts, tz=UTC).strftime("%Y-%m-%d %H:%M:%S")


def _fmt_float(value: Any, digits: int) -> str:
    try:
        v = float(value)
    except (TypeError, ValueError):
        return "-"
    if not math.isfinite(v):
        return "-"
    return f"{v:.{digits}f}"


def _fmt_exec(value: Any) -> str:
    try:
        v = float(value)
    except (TypeError, ValueError):
        return "无数据"
    if not math.isfinite(v):
        return "深度不足（当前size不可执行）"
    return f"{v:.4f}"
