from __future__ import annotations

import time
from dataclasses import dataclass
from enum import Enum
from typing import Callable, Protocol

from .model import toxic_move


class EngineState(str, Enum):
    IDLE = "IDLE"
    POSTING = "POSTING"
    VERIFYING = "VERIFYING"
    CHASING = "CHASING"
    REPLACING = "REPLACING"
    SAFE_MODE = "SAFE_MODE"


class OrderGateway(Protocol):
    def place_order(self, token_id: str, price: float, size: float, post_only: bool = True) -> str:
        ...

    def cancel_order(self, order_id: str) -> bool:
        ...

    def is_order_open(self, order_id: str) -> bool:
        ...


@dataclass(frozen=True)
class FrozenToxicRef:
    direction: str
    ref_price: float
    toxic_move: float
    kill_level: float


@dataclass(frozen=True)
class ReplaceResult:
    replaced: bool
    reason: str
    new_order_id: str | None = None


class ExecutionEngine:
    def __init__(
        self,
        *,
        max_chase_per_epoch: int = 3,
        max_chase_ticks: int = 2,
        min_order_alive_ms: int = 500,
        cancel_timeout_ms: int = 1500,
        toxic_floor: float = 20.0,
        toxic_cap: float = 120.0,
        clock: Callable[[], float] = time.monotonic,
        sleeper: Callable[[float], None] = time.sleep,
    ) -> None:
        self.max_chase_per_epoch = max_chase_per_epoch
        self.max_chase_ticks = max_chase_ticks
        self.min_order_alive_ms = min_order_alive_ms
        self.cancel_timeout_ms = cancel_timeout_ms
        self.toxic_floor = toxic_floor
        self.toxic_cap = toxic_cap
        self.clock = clock
        self.sleeper = sleeper

        self.state: EngineState = EngineState.IDLE
        self.current_epoch_id: int | None = None
        self.safe_mode_reason: str | None = None
        self.global_safe_mode = False

        self.epoch_has_confirmed_entry = False
        self.open_order_id: str | None = None
        self.order_created_ms: float | None = None
        self.chase_count = 0
        self.chase_ticks = 0

        self.frozen_toxic_ref: FrozenToxicRef | None = None

    def on_epoch_start(self, epoch_id: int) -> None:
        self.current_epoch_id = epoch_id
        self.safe_mode_reason = None
        self.epoch_has_confirmed_entry = False
        self.open_order_id = None
        self.order_created_ms = None
        self.chase_count = 0
        self.chase_ticks = 0
        self.frozen_toxic_ref = None
        self.state = EngineState.SAFE_MODE if self.global_safe_mode else EngineState.IDLE

    def enter_safe_mode(self, reason: str, global_scope: bool = False) -> None:
        self.state = EngineState.SAFE_MODE
        self.safe_mode_reason = reason
        if global_scope:
            self.global_safe_mode = True

    def can_enter_new_position(self) -> bool:
        return (
            self.state != EngineState.SAFE_MODE
            and not self.epoch_has_confirmed_entry
            and self.open_order_id is None
        )

    def freeze_toxic_reference(self, *, direction: str, ref_price: float, buffer_vol: float) -> FrozenToxicRef:
        t_move = toxic_move(buffer_vol=buffer_vol, toxic_floor=self.toxic_floor, toxic_cap=self.toxic_cap)
        kill_level = ref_price - t_move if direction == "UP" else ref_price + t_move
        self.frozen_toxic_ref = FrozenToxicRef(
            direction=direction,
            ref_price=ref_price,
            toxic_move=t_move,
            kill_level=kill_level,
        )
        return self.frozen_toxic_ref

    def toxic_breached(self, p_now: float) -> bool:
        if self.frozen_toxic_ref is None:
            return False
        if self.frozen_toxic_ref.direction == "UP":
            return p_now <= self.frozen_toxic_ref.kill_level
        return p_now >= self.frozen_toxic_ref.kill_level

    def place_entry_order(
        self,
        gateway: OrderGateway,
        *,
        token_id: str,
        proposed_price: float,
        size: float,
        limit_max: float,
    ) -> str | None:
        if not self.can_enter_new_position():
            return None

        price = min(proposed_price, limit_max)
        self.state = EngineState.POSTING
        order_id = gateway.place_order(token_id=token_id, price=price, size=size, post_only=True)
        self.open_order_id = order_id
        self.order_created_ms = self._now_ms()
        self.state = EngineState.VERIFYING
        return order_id

    def confirm_open(self, gateway: OrderGateway) -> bool:
        if self.open_order_id is None:
            return False

        is_open = gateway.is_order_open(self.open_order_id)
        if is_open:
            self.epoch_has_confirmed_entry = True
            self.state = EngineState.CHASING
            return True

        self.open_order_id = None
        self.order_created_ms = None
        self.state = EngineState.IDLE
        return False

    def guard_ev_during_chase(self, gateway: OrderGateway, *, q_exec_size: float, limit_max: float) -> bool:
        if q_exec_size <= limit_max:
            return True
        canceled = self._cancel_with_confirm(gateway)
        if canceled:
            self.state = EngineState.IDLE
            self.open_order_id = None
        return False

    def guard_toxic_flow(self, gateway: OrderGateway, *, p_now: float) -> bool:
        if not self.toxic_breached(p_now):
            return False
        canceled = self._cancel_with_confirm(gateway)
        if canceled:
            self.state = EngineState.IDLE
            self.open_order_id = None
        return True

    def atomic_replace(
        self,
        gateway: OrderGateway,
        *,
        token_id: str,
        new_price: float,
        size: float,
        limit_max: float,
    ) -> ReplaceResult:
        if self.open_order_id is None:
            return ReplaceResult(replaced=False, reason="NO_OPEN_ORDER")

        if self.chase_count >= self.max_chase_per_epoch:
            return ReplaceResult(replaced=False, reason="MAX_CHASE_PER_EPOCH")

        if self.chase_ticks >= self.max_chase_ticks:
            return ReplaceResult(replaced=False, reason="MAX_CHASE_TICKS")

        if new_price > limit_max:
            return ReplaceResult(replaced=False, reason="Q_EXEC_ABOVE_LIMIT_MAX")

        if self.order_created_ms is not None:
            age = self._now_ms() - self.order_created_ms
            if age < self.min_order_alive_ms:
                return ReplaceResult(replaced=False, reason="MIN_ORDER_ALIVE_NOT_REACHED")

        self.state = EngineState.REPLACING
        canceled = self._cancel_with_confirm(gateway)
        if not canceled:
            self.enter_safe_mode("CANCEL_CONFIRM_TIMEOUT", global_scope=False)
            return ReplaceResult(replaced=False, reason="CANCEL_CONFIRM_TIMEOUT")

        price = min(new_price, limit_max)
        order_id = gateway.place_order(token_id=token_id, price=price, size=size, post_only=True)
        self.open_order_id = order_id
        self.order_created_ms = self._now_ms()
        self.chase_count += 1
        self.chase_ticks += 1
        self.state = EngineState.VERIFYING
        return ReplaceResult(replaced=True, reason="REPLACED", new_order_id=order_id)

    def reconcile_order_closed(self, gateway: OrderGateway) -> str | None:
        if self.open_order_id is None:
            return None
        if gateway.is_order_open(self.open_order_id):
            return None
        closed_id = self.open_order_id
        self.open_order_id = None
        self.order_created_ms = None
        if self.state != EngineState.SAFE_MODE:
            self.state = EngineState.IDLE
        return closed_id

    def graceful_close_open_order(self, gateway: OrderGateway) -> tuple[bool, str]:
        if self.open_order_id is None:
            return True, "NO_OPEN_ORDER"

        canceled = self._cancel_with_confirm(gateway)
        if canceled:
            self.state = EngineState.IDLE if self.state != EngineState.SAFE_MODE else self.state
            return True, "CANCELED"
        return False, "CANCEL_CONFIRM_TIMEOUT"

    def _cancel_with_confirm(self, gateway: OrderGateway) -> bool:
        if self.open_order_id is None:
            return True

        target_order = self.open_order_id
        for _ in range(2):
            gateway.cancel_order(target_order)
            if self._wait_until_cancel_confirmed(gateway, target_order, self.cancel_timeout_ms):
                self.open_order_id = None
                self.order_created_ms = None
                return True
        return False

    def _wait_until_cancel_confirmed(self, gateway: OrderGateway, order_id: str, timeout_ms: int) -> bool:
        start = self._now_ms()
        while (self._now_ms() - start) <= timeout_ms:
            if not gateway.is_order_open(order_id):
                return True
            self.sleeper(0.05)
        return not gateway.is_order_open(order_id)

    def _now_ms(self) -> float:
        return self.clock() * 1000.0
