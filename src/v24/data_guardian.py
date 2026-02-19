from __future__ import annotations

import multiprocessing as mp
import signal
import time
from collections import defaultdict
from datetime import UTC, datetime
from pathlib import Path
from queue import Empty
from typing import Any

import polars as pl

from .runtime_qos import lower_process_priority
from .schemas import EVENT_PROCESS_HEALTH, FlatRecorderEvent, filter_columns, infer_table_name


class DataGuardian(mp.Process):
    def __init__(
        self,
        queue: mp.Queue,
        *,
        data_lake_root: Path,
        flush_rows: int = 10000,
        flush_sec: float = 60.0,
        nice_delta: int = 10,
    ) -> None:
        super().__init__(daemon=True)
        self.queue = queue
        self.data_lake_root = data_lake_root
        self.flush_rows = max(1, int(flush_rows))
        self.flush_sec = max(1.0, float(flush_sec))
        self.nice_delta = max(0, int(nice_delta))
        self.shutdown_requested = False
        self._shutdown_started_at: float | None = None
        self._buffer: list[FlatRecorderEvent] = []
        self._last_flush_ts = time.time()
        self._file_seq = 0

    def run(self) -> None:
        self._setup_signals()
        lower_process_priority(self.nice_delta)
        self.data_lake_root.mkdir(parents=True, exist_ok=True)
        self._emit_health("started", extra={"pid": self.pid})

        while True:
            if self.shutdown_requested:
                if self._shutdown_started_at is None:
                    self._shutdown_started_at = time.time()
                drained = self._drain_queue_once()
                if not drained:
                    if time.time() - self._shutdown_started_at < 2.0:
                        time.sleep(0.05)
                        continue
                    break
                continue

            try:
                item = self.queue.get(timeout=0.5)
            except Empty:
                self._maybe_flush()
                continue
            except Exception:
                self._maybe_flush()
                continue

            if item is None:
                self.shutdown_requested = True
                continue

            if isinstance(item, dict):
                self._buffer.append(item)
            self._maybe_flush()

        flush_ok = self._flush(force=True)
        self._emit_health(
            "shutdown_flush_summary",
            extra={
                "remaining_buffer_rows": len(self._buffer),
                "flush_success": flush_ok,
            },
        )
        self._flush(force=True)

    def _setup_signals(self) -> None:
        signal.signal(signal.SIGTERM, self._on_signal)
        signal.signal(signal.SIGINT, self._on_signal)

    def _on_signal(self, signum: int, _frame: Any) -> None:
        self.shutdown_requested = True
        self._emit_health("signal_received", extra={"signal": int(signum)})

    def _drain_queue_once(self) -> bool:
        drained_any = False
        while True:
            try:
                item = self.queue.get(timeout=0.05)
            except Empty:
                break
            except Exception:
                break
            if item is None:
                continue
            if isinstance(item, dict):
                self._buffer.append(item)
                drained_any = True
        self._flush(force=True)
        return drained_any

    def _maybe_flush(self) -> None:
        now = time.time()
        if len(self._buffer) >= self.flush_rows:
            self._flush(force=True)
            return
        if (now - self._last_flush_ts) >= self.flush_sec and self._buffer:
            self._flush(force=True)

    def _flush(self, force: bool = False) -> bool:
        if not self._buffer and not force:
            return True
        if not self._buffer:
            self._last_flush_ts = time.time()
            return True

        by_table: dict[str, list[FlatRecorderEvent]] = defaultdict(list)
        for event in self._buffer:
            if not isinstance(event, dict):
                continue
            table = infer_table_name(event)
            by_table[table].append(filter_columns(event))

        all_ok = True
        for table, rows in by_table.items():
            if not rows:
                continue
            ts_any = _to_epoch_seconds(rows[0].get("ts"))
            dt = datetime.fromtimestamp(ts_any, tz=UTC).strftime("%Y-%m-%d")
            base = self.data_lake_root / table / f"dt={dt}"
            base.mkdir(parents=True, exist_ok=True)
            self._file_seq += 1
            file_path = base / f"part-{int(time.time())}-{self.pid}-{self._file_seq}.parquet"
            try:
                pl.DataFrame(rows).write_parquet(file_path, compression="snappy")
            except Exception:
                all_ok = False

        self._buffer.clear()
        self._last_flush_ts = time.time()
        return all_ok

    def _emit_health(self, reason: str, *, extra: dict[str, Any] | None = None) -> None:
        event: FlatRecorderEvent = {
            "ts": int(time.time()),
            "event_type": EVENT_PROCESS_HEALTH,
            "reason": reason,
        }
        if extra:
            for key, value in extra.items():
                if isinstance(value, (int, float, str, bool)) or value is None:
                    event[key] = value
        self._buffer.append(event)
        if reason in {"started", "signal_received", "shutdown_flush_summary"}:
            self._flush(force=True)
        else:
            self._maybe_flush()


def _to_epoch_seconds(value: Any) -> int:
    if not isinstance(value, (int, float)):
        return int(time.time())
    out = int(value)
    if out > 10_000_000_000:
        out = out // 1000
    return max(0, out)
