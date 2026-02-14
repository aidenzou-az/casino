from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any


def utc_day(ts: int) -> str:
    return datetime.fromtimestamp(ts, tz=UTC).strftime("%Y-%m-%d")


def _to_int(value: Any) -> int | None:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _to_finite_float(value: Any) -> float | None:
    try:
        out = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(out):
        return None
    return out


def _clip_unit(value: Any, default: float = 0.0) -> float:
    parsed = _to_finite_float(value)
    if parsed is None:
        return default
    return max(0.0, min(1.0, parsed))


@dataclass(frozen=True)
class OrderMeta:
    order_id: str
    direction: str
    epoch_end: int
    token_id: str | None


@dataclass
class FillRecord:
    order_id: str
    direction: str
    epoch_end: int
    fill_ts: int
    price: float
    size: float
    fee_rate: float

    settled: bool = False
    settled_ts: int | None = None
    outcome: str | None = None
    payout_per_share: float = 0.0
    gross_cost: float = 0.0
    fee_cost: float = 0.0
    slippage_cost_usdc: float = 0.0
    latency_drag_cost_usdc: float = 0.0
    pnl_gross_usdc: float = 0.0
    pnl_net_usdc: float = 0.0
    payout: float = 0.0
    pnl: float = 0.0
    q_ref: float | None = None
    q_fill: float | None = None
    fee_paid_usdc: float | None = None


@dataclass
class DayPnlStats:
    day: str
    settled_fills: int = 0
    wins: int = 0
    losses: int = 0
    pushes: int = 0

    gross_cost: float = 0.0
    payout: float = 0.0
    fee_cost: float = 0.0
    slippage_cost_usdc: float = 0.0
    latency_drag_cost_usdc: float = 0.0
    pnl_gross_usdc: float = 0.0
    pnl_net_usdc: float = 0.0
    realized_pnl: float = 0.0

    def as_report(self, *, closed: bool, now_ts: int, unresolved_count: int, unresolved_cost: float) -> dict[str, Any]:
        win_rate = (self.wins / self.settled_fills) if self.settled_fills else 0.0
        roi_on_cost = (self.realized_pnl / self.gross_cost) if self.gross_cost > 0 else 0.0
        return {
            "period": "day_pnl",
            "closed": closed,
            "closed_at": now_ts,
            "day": self.day,
            "settled_fills": self.settled_fills,
            "wins": self.wins,
            "losses": self.losses,
            "pushes": self.pushes,
            "win_rate": win_rate,
            "gross_cost": self.gross_cost,
            "payout": self.payout,
            "fee_cost": self.fee_cost,
            "slippage_cost_usdc": self.slippage_cost_usdc,
            "latency_drag_cost_usdc": self.latency_drag_cost_usdc,
            "pnl_gross_usdc": self.pnl_gross_usdc,
            "pnl_net_usdc": self.pnl_net_usdc,
            "realized_pnl": self.realized_pnl,
            "roi_on_cost": roi_on_cost,
            "unresolved_fills": unresolved_count,
            "unresolved_cost": unresolved_cost,
        }


class PnLTracker:
    def __init__(self) -> None:
        self._orders: dict[str, OrderMeta] = {}
        self._fills: list[FillRecord] = []
        self._epoch_marks: dict[int, tuple[float, float, int]] = {}
        self._daily: dict[str, DayPnlStats] = {}
        self._missing_meta_fills = 0

    def ingest_tick(self, payload: dict[str, Any], ts: int) -> None:
        epoch_end = _to_int(payload.get("epoch_end"))
        strike = _to_finite_float(payload.get("strike"))
        p_now = _to_finite_float(payload.get("P_now"))
        if epoch_end is not None and strike is not None and p_now is not None:
            prev = self._epoch_marks.get(epoch_end)
            if prev is None or ts >= prev[2]:
                self._epoch_marks[epoch_end] = (strike, p_now, ts)

        actions = payload.get("execution_actions")
        if not isinstance(actions, list):
            return

        fee_rate = _clip_unit(payload.get("Est_Maker_Friction"), default=0.0)
        for action in actions:
            if not isinstance(action, dict):
                continue
            name = str(action.get("action") or "").lower()

            if name == "place":
                self._ingest_place_action(action, payload)
                continue

            if name == "replace":
                old_id = str(action.get("old_order_id") or "")
                new_id = str(action.get("new_order_id") or "")
                if old_id and new_id and old_id in self._orders:
                    self._orders[new_id] = self._orders[old_id]
                continue

            if name == "fill":
                order_id = str(action.get("order_id") or "")
                price = _to_finite_float(action.get("price"))
                size = _to_finite_float(action.get("size"))
                if not order_id or price is None or size is None or size <= 0:
                    continue

                order = self._orders.get(order_id)
                if order is None:
                    self._missing_meta_fills += 1
                    continue

                self._fills.append(
                    FillRecord(
                        order_id=order_id,
                        direction=order.direction,
                        epoch_end=order.epoch_end,
                        fill_ts=ts,
                        price=price,
                        size=size,
                        fee_rate=fee_rate,
                        q_ref=_to_finite_float(action.get("q_ref")),
                        q_fill=_to_finite_float(action.get("q_fill")) or price,
                        fee_paid_usdc=_to_finite_float(action.get("fee_paid_usdc")),
                        slippage_cost_usdc=max(0.0, _to_finite_float(action.get("slippage_cost_usdc")) or 0.0),
                        latency_drag_cost_usdc=max(0.0, _to_finite_float(action.get("latency_drag_cost_usdc")) or 0.0),
                    )
                )

    def settle_epoch(self, epoch_end: int, settle_ts: int) -> int:
        if epoch_end not in self._epoch_marks:
            return 0

        strike, p_end, _ = self._epoch_marks[epoch_end]
        if p_end > strike:
            outcome = "UP"
        elif p_end < strike:
            outcome = "DOWN"
        else:
            outcome = "TIE"

        # Epoch [T-15m, T) belongs to the day containing T-1s.
        settled_day = utc_day(max(0, epoch_end - 1))
        daily = self._daily.setdefault(settled_day, DayPnlStats(day=settled_day))

        settled = 0
        for fill in self._fills:
            if fill.settled or fill.epoch_end != epoch_end:
                continue

            payout_per_share = 0.5 if outcome == "TIE" else (1.0 if fill.direction == outcome else 0.0)
            gross_cost = fill.price * fill.size
            fee_cost = fill.fee_paid_usdc if fill.fee_paid_usdc is not None else (gross_cost * fill.fee_rate)
            slippage_cost = fill.slippage_cost_usdc
            latency_cost = fill.latency_drag_cost_usdc
            payout = fill.size * payout_per_share
            pnl_gross = payout - gross_cost
            pnl_net = pnl_gross - fee_cost - slippage_cost - latency_cost

            fill.settled = True
            fill.settled_ts = settle_ts
            fill.outcome = outcome
            fill.payout_per_share = payout_per_share
            fill.gross_cost = gross_cost
            fill.fee_cost = fee_cost
            fill.pnl_gross_usdc = pnl_gross
            fill.pnl_net_usdc = pnl_net
            fill.payout = payout
            fill.pnl = pnl_net

            daily.settled_fills += 1
            daily.gross_cost += gross_cost
            daily.fee_cost += fee_cost
            daily.slippage_cost_usdc += slippage_cost
            daily.latency_drag_cost_usdc += latency_cost
            daily.pnl_gross_usdc += pnl_gross
            daily.pnl_net_usdc += pnl_net
            daily.payout += payout
            daily.realized_pnl += pnl_net
            if payout_per_share == 0.5:
                daily.pushes += 1
            elif payout_per_share == 1.0:
                daily.wins += 1
            else:
                daily.losses += 1

            settled += 1

        return settled

    def settle_until(self, now_ts: int) -> int:
        pending_epochs = sorted({fill.epoch_end for fill in self._fills if (not fill.settled) and fill.epoch_end <= now_ts})
        settled = 0
        for epoch_end in pending_epochs:
            settled += self.settle_epoch(epoch_end, settle_ts=now_ts)
        return settled

    def day_report(self, day: str, *, now_ts: int, closed: bool) -> dict[str, Any]:
        base = self._daily.get(day)
        if base is None:
            base = DayPnlStats(day=day)

        unresolved = [fill for fill in self._fills if (not fill.settled) and utc_day(fill.fill_ts) == day]
        unresolved_count = len(unresolved)
        unresolved_cost = sum(fill.price * fill.size for fill in unresolved)

        report = base.as_report(
            closed=closed,
            now_ts=now_ts,
            unresolved_count=unresolved_count,
            unresolved_cost=unresolved_cost,
        )
        report["missing_meta_fills"] = self._missing_meta_fills
        return report

    def overall_report(self, *, now_ts: int) -> dict[str, Any]:
        settled = [fill for fill in self._fills if fill.settled]
        unresolved = [fill for fill in self._fills if not fill.settled]

        settled_fills = len(settled)
        wins = sum(1 for fill in settled if fill.payout_per_share == 1.0)
        losses = sum(1 for fill in settled if fill.payout_per_share == 0.0)
        pushes = sum(1 for fill in settled if fill.payout_per_share == 0.5)

        gross_cost = sum(fill.gross_cost for fill in settled)
        payout = sum(fill.payout for fill in settled)
        fee_cost = sum(fill.fee_cost for fill in settled)
        slippage_cost = sum(fill.slippage_cost_usdc for fill in settled)
        latency_drag_cost = sum(fill.latency_drag_cost_usdc for fill in settled)
        pnl_gross = sum(fill.pnl_gross_usdc for fill in settled)
        pnl_net = sum(fill.pnl_net_usdc for fill in settled)
        realized_pnl = sum(fill.pnl for fill in settled)

        unresolved_cost = sum(fill.price * fill.size for fill in unresolved)

        return {
            "period": "overall_pnl",
            "as_of": now_ts,
            "settled_fills": settled_fills,
            "wins": wins,
            "losses": losses,
            "pushes": pushes,
            "win_rate": (wins / settled_fills) if settled_fills else 0.0,
            "gross_cost": gross_cost,
            "payout": payout,
            "fee_cost": fee_cost,
            "slippage_cost_usdc": slippage_cost,
            "latency_drag_cost_usdc": latency_drag_cost,
            "pnl_gross_usdc": pnl_gross,
            "pnl_net_usdc": pnl_net,
            "realized_pnl": realized_pnl,
            "roi_on_cost": (realized_pnl / gross_cost) if gross_cost > 0 else 0.0,
            "unresolved_fills": len(unresolved),
            "unresolved_cost": unresolved_cost,
            "missing_meta_fills": self._missing_meta_fills,
        }

    def settled_fill_count(self) -> int:
        return sum(1 for fill in self._fills if fill.settled)

    def _ingest_place_action(self, action: dict[str, Any], payload: dict[str, Any]) -> None:
        order_id = str(action.get("order_id") or "")
        direction = str(action.get("direction") or "").upper()
        if not order_id or direction not in {"UP", "DOWN"}:
            return

        epoch_end = _to_int(payload.get("epoch_end"))
        if epoch_end is None:
            return

        token_id = action.get("token_id")
        token_text = str(token_id) if token_id is not None else None
        self._orders[order_id] = OrderMeta(
            order_id=order_id,
            direction=direction,
            epoch_end=epoch_end,
            token_id=token_text,
        )
