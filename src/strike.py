from __future__ import annotations

from dataclasses import dataclass


@dataclass
class StrikeTracker:
    """Tracks per-epoch strike so rolling markets use a stable strike reference."""

    default_epoch_seconds: int = 900

    def __post_init__(self) -> None:
        self._strikes: dict[int, float] = {}

    def get(self, epoch_end_ts: int) -> float | None:
        return self._strikes.get(epoch_end_ts)

    def set_if_missing(self, epoch_end_ts: int, value: float) -> float:
        if epoch_end_ts not in self._strikes:
            self._strikes[epoch_end_ts] = float(value)
        return self._strikes[epoch_end_ts]

    def resolve_strike(
        self,
        *,
        epoch_end_ts: int,
        event_start_ts: int | None,
        now_ts: int,
        p_now: float,
        strike_hint: float | None,
    ) -> float | None:
        existing = self.get(epoch_end_ts)
        if existing is not None:
            return existing

        if strike_hint is not None and strike_hint > 0:
            return self.set_if_missing(epoch_end_ts, strike_hint)

        start_ts = event_start_ts if event_start_ts is not None else (epoch_end_ts - self.default_epoch_seconds)
        if now_ts >= start_ts:
            return self.set_if_missing(epoch_end_ts, p_now)

        return None

    def cleanup(self, now_ts: int, ttl_epochs: int = 6) -> None:
        ttl_seconds = ttl_epochs * self.default_epoch_seconds
        stale = [epoch for epoch in self._strikes if epoch < (now_ts - ttl_seconds)]
        for epoch in stale:
            self._strikes.pop(epoch, None)
