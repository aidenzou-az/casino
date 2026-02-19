from __future__ import annotations

from typing import Any

FlatValue = int | float | str | bool | None
FlatRecorderEvent = dict[str, FlatValue]

EVENT_TICK_SNAPSHOT = "tick_snapshot"
EVENT_ORDER_EVENT = "order_event"
EVENT_CONFIG_UPDATE = "config_update"
EVENT_PROCESS_HEALTH = "process_health"

TICK_COLUMNS = (
    "ts",
    "event_type",
    "strategy_id",
    "mode",
    "snapshot_seq",
    "market_slug",
    "condition_id",
    "up_token_id",
    "down_token_id",
    "epoch_end",
    "decision",
    "decision_reason",
    "p_now",
    "strike",
    "sigma_used",
    "p_win",
    "q_exec_size",
    "q_exec_final",
    "limit_max",
    "spread",
    "m_eff",
    "collector_ok",
)

ORDER_COLUMNS = (
    "ts",
    "event_type",
    "strategy_id",
    "mode",
    "order_id",
    "action",
    "direction",
    "token_id",
    "price",
    "size",
    "status",
    "q_ref",
    "q_fill",
    "fee_paid_usdc",
    "slippage_cost_usdc",
    "latency_drag_cost_usdc",
    "epoch_end",
)

CONFIG_COLUMNS = (
    "ts",
    "event_type",
    "strategy_id",
    "mode",
    "config_version",
    "source",
    "promoted",
    "reason",
)


def infer_table_name(event: FlatRecorderEvent) -> str:
    event_type = str(event.get("event_type") or "")
    if event_type == EVENT_TICK_SNAPSHOT:
        return "tick_data"
    if event_type == EVENT_ORDER_EVENT:
        return "order_data"
    if event_type == EVENT_CONFIG_UPDATE:
        return "config_history"
    return "process_health"


def filter_columns(event: FlatRecorderEvent) -> dict[str, Any]:
    table = infer_table_name(event)
    if table == "tick_data":
        allowed = set(TICK_COLUMNS)
    elif table == "order_data":
        allowed = set(ORDER_COLUMNS)
    elif table == "config_history":
        allowed = set(CONFIG_COLUMNS)
    else:
        allowed = set(event.keys())
    return {k: v for k, v in event.items() if k in allowed}

