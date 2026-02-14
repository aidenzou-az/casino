from __future__ import annotations

import time
from dataclasses import dataclass


@dataclass(frozen=True)
class EpochWindow:
    epoch_id: int
    start_ts: int
    end_ts: int


def utc_now_ts() -> int:
    return int(time.time())


def floor_to_epoch(ts: int, epoch_seconds: int = 900) -> int:
    return (ts // epoch_seconds) * epoch_seconds


def ceil_to_epoch(ts: int, epoch_seconds: int = 900) -> int:
    floored = floor_to_epoch(ts, epoch_seconds)
    if floored == ts:
        return ts
    return floored + epoch_seconds


def current_epoch_window(ts: int | None = None, epoch_seconds: int = 900) -> EpochWindow:
    now = utc_now_ts() if ts is None else ts
    start = floor_to_epoch(now, epoch_seconds)
    end = start + epoch_seconds
    return EpochWindow(epoch_id=end, start_ts=start, end_ts=end)


def minutes_remaining(epoch_end_ts: int, now_ts: int | None = None) -> float:
    now = utc_now_ts() if now_ts is None else now_ts
    return max(0.0, (epoch_end_ts - now) / 60.0)


def epoch_candidates(ts: int | None = None, epoch_seconds: int = 900) -> list[int]:
    now = utc_now_ts() if ts is None else ts
    base = floor_to_epoch(now, epoch_seconds)
    return [base, base - epoch_seconds, base + epoch_seconds]
