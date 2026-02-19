from __future__ import annotations

import multiprocessing as mp
import time
from dataclasses import dataclass
from pathlib import Path
from queue import Full
from typing import Any

from ..config import BotConfig
from ..logger import JsonlLogger
from .data_guardian import DataGuardian
from .runtime_qos import try_apply_taskpolicy_with_log
from .schemas import EVENT_CONFIG_UPDATE, EVENT_ORDER_EVENT, EVENT_PROCESS_HEALTH, EVENT_TICK_SNAPSHOT, FlatRecorderEvent


@dataclass
class RecorderStats:
    enqueued_total: int = 0
    dropped_total: int = 0
    flatten_error_total: int = 0


class RecorderClient:
    def __init__(
        self,
        queue: mp.Queue | None,
        *,
        enabled: bool,
        strategy_id: str,
        mode: str,
    ) -> None:
        self.queue = queue
        self.enabled = enabled
        self.strategy_id = strategy_id
        self.mode = mode
        self.stats = RecorderStats()

    def emit_tick_snapshot(self, payload: dict[str, Any], *, snapshot_seq: int | None = None) -> None:
        flat = _flatten_mapping(payload)
        if flat is None:
            self.stats.flatten_error_total += 1
            return
        event: FlatRecorderEvent = {
            "ts": _pick_ts(payload),
            "event_type": EVENT_TICK_SNAPSHOT,
            "strategy_id": self.strategy_id,
            "mode": self.mode,
            **flat,
        }
        if snapshot_seq is not None:
            event["snapshot_seq"] = int(snapshot_seq)
        self.try_enqueue_flat(event)

    def emit_order_events(self, payload: dict[str, Any]) -> None:
        actions = payload.get("execution_actions")
        if not isinstance(actions, list):
            return
        base_ts = _pick_ts(payload)
        epoch_end = _to_scalar(payload.get("epoch_end"))
        for action in actions:
            if not isinstance(action, dict):
                continue
            flat_action = _flatten_mapping(action)
            if flat_action is None:
                self.stats.flatten_error_total += 1
                continue
            event: FlatRecorderEvent = {
                "ts": base_ts,
                "event_type": EVENT_ORDER_EVENT,
                "strategy_id": self.strategy_id,
                "mode": self.mode,
                "epoch_end": epoch_end,
                **flat_action,
            }
            self.try_enqueue_flat(event)

    def emit_config_update(self, payload: dict[str, Any]) -> None:
        flat = _flatten_mapping(payload)
        if flat is None:
            self.stats.flatten_error_total += 1
            return
        event: FlatRecorderEvent = {
            "ts": int(time.time()),
            "event_type": EVENT_CONFIG_UPDATE,
            "strategy_id": self.strategy_id,
            "mode": self.mode,
            **flat,
        }
        self.try_enqueue_flat(event)

    def emit_process_health(self, reason: str, **extra: Any) -> None:
        event: FlatRecorderEvent = {
            "ts": int(time.time()),
            "event_type": EVENT_PROCESS_HEALTH,
            "strategy_id": self.strategy_id,
            "mode": self.mode,
            "reason": reason,
            "enqueued_total": self.stats.enqueued_total,
            "dropped_total": self.stats.dropped_total,
            "recorder_flatten_error_count": self.stats.flatten_error_total,
        }
        for key, value in extra.items():
            scalar = _to_scalar(value)
            if scalar is not None:
                event[str(key)] = scalar
        self.try_enqueue_flat(event)

    def try_enqueue_flat(self, event: FlatRecorderEvent) -> None:
        if not self.enabled or self.queue is None:
            return
        try:
            self.queue.put_nowait(event)
            self.stats.enqueued_total += 1
        except Full:
            self.stats.dropped_total += 1
        except Exception:
            self.stats.dropped_total += 1


@dataclass
class RecorderPipeline:
    client: RecorderClient
    guardian: DataGuardian | None

    def stop(self, timeout_s: float = 5.0) -> None:
        self.client.emit_process_health("stop_requested")
        if self.client.queue is not None:
            try:
                self.client.queue.put_nowait(None)
            except Exception:
                pass
        if self.guardian is None:
            return
        self.guardian.join(timeout_s)
        if self.guardian.is_alive():
            self.guardian.terminate()
            self.guardian.join(timeout_s)


def build_recorder_pipeline(
    config: BotConfig,
    *,
    strategy_id: str,
    mode: str,
    log_path: Path,
) -> RecorderPipeline:
    if not config.v24_enabled:
        return RecorderPipeline(client=RecorderClient(None, enabled=False, strategy_id=strategy_id, mode=mode), guardian=None)

    queue: mp.Queue = mp.Queue(maxsize=config.recorder_queue_size)
    guardian = DataGuardian(
        queue,
        data_lake_root=config.data_lake_root,
        flush_rows=config.recorder_flush_rows,
        flush_sec=config.recorder_flush_sec,
    )
    guardian.start()
    if guardian.pid is not None:
        try_apply_taskpolicy_with_log(log_path, guardian.pid, role="data_guardian")
    client = RecorderClient(queue, enabled=True, strategy_id=strategy_id, mode=mode)
    client.emit_process_health("started", guardian_pid=guardian.pid)
    return RecorderPipeline(client=client, guardian=guardian)


def _flatten_mapping(payload: dict[str, Any]) -> FlatRecorderEvent | None:
    flat: FlatRecorderEvent = {}
    try:
        _flatten_into(payload, flat, prefix="")
    except Exception:
        return None
    return flat


def _flatten_into(value: Any, out: FlatRecorderEvent, *, prefix: str) -> None:
    if isinstance(value, dict):
        for k, v in value.items():
            key = str(k)
            next_prefix = f"{prefix}_{key}" if prefix else key
            _flatten_into(v, out, prefix=next_prefix)
        return
    if isinstance(value, list):
        for idx, item in enumerate(value):
            next_prefix = f"{prefix}_{idx}" if prefix else str(idx)
            _flatten_into(item, out, prefix=next_prefix)
        return
    scalar = _to_scalar(value)
    if scalar is None and value is not None:
        raise TypeError(f"unsupported value type at {prefix}: {type(value)!r}")
    out[prefix] = scalar


def _to_scalar(value: Any) -> int | float | str | bool | None:
    if value is None:
        return None
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float, str)):
        return value
    return None


def _pick_ts(payload: dict[str, Any]) -> int:
    candidates = (
        payload.get("timestamps"),
        payload.get("decision_ts"),
        payload.get("ts"),
        int(time.time()),
    )
    for item in candidates:
        if isinstance(item, (int, float)):
            out = int(item)
            if out > 10_000_000_000:
                out = out // 1000
            return max(0, out)
    return int(time.time())

