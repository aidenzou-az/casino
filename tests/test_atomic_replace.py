from src.execution import EngineState, ExecutionEngine


class FakeClock:
    def __init__(self) -> None:
        self.t = 0.0

    def __call__(self) -> float:
        return self.t

    def sleep(self, seconds: float) -> None:
        self.t += seconds


class FakeGateway:
    def __init__(self, cancel_confirms: bool) -> None:
        self.cancel_confirms = cancel_confirms
        self.counter = 0
        self.open_orders: set[str] = set()
        self.calls: list[str] = []
        self.cancel_calls = 0

    def place_order(self, token_id: str, price: float, size: float, post_only: bool = True) -> str:
        self.counter += 1
        order_id = f"o{self.counter}"
        self.open_orders.add(order_id)
        self.calls.append(f"place:{order_id}")
        return order_id

    def cancel_order(self, order_id: str) -> bool:
        self.cancel_calls += 1
        self.calls.append(f"cancel:{order_id}")
        if self.cancel_confirms:
            self.open_orders.discard(order_id)
        return True

    def is_order_open(self, order_id: str) -> bool:
        return order_id in self.open_orders


def test_atomic_replace_waits_for_cancel_confirmation_before_new_place() -> None:
    clock = FakeClock()
    gateway = FakeGateway(cancel_confirms=True)
    engine = ExecutionEngine(clock=clock, sleeper=clock.sleep, min_order_alive_ms=500)

    engine.on_epoch_start(epoch_id=1)
    old_id = engine.place_entry_order(gateway, token_id="UP", proposed_price=0.50, size=10, limit_max=0.60)
    assert old_id is not None

    clock.t += 1.0  # 1000ms > min_order_alive_ms
    out = engine.atomic_replace(
        gateway,
        token_id="UP",
        new_price=0.51,
        size=10,
        limit_max=0.60,
    )

    assert out.replaced is True
    assert out.new_order_id is not None
    assert gateway.calls[0].startswith("place:")
    assert gateway.calls[1] == f"cancel:{old_id}"
    assert gateway.calls[2].startswith("place:")
    assert len(gateway.open_orders) == 1
    assert old_id not in gateway.open_orders


def test_atomic_replace_timeout_enters_epoch_safe_mode_and_no_double_open() -> None:
    clock = FakeClock()
    gateway = FakeGateway(cancel_confirms=False)
    engine = ExecutionEngine(
        clock=clock,
        sleeper=clock.sleep,
        min_order_alive_ms=500,
        cancel_timeout_ms=1500,
    )

    engine.on_epoch_start(epoch_id=1)
    old_id = engine.place_entry_order(gateway, token_id="UP", proposed_price=0.50, size=10, limit_max=0.60)
    assert old_id is not None

    clock.t += 1.0
    out = engine.atomic_replace(
        gateway,
        token_id="UP",
        new_price=0.51,
        size=10,
        limit_max=0.60,
    )

    assert out.replaced is False
    assert out.reason == "CANCEL_CONFIRM_TIMEOUT"
    assert engine.state == EngineState.SAFE_MODE
    assert gateway.cancel_calls == 2  # retry once
    assert gateway.counter == 1  # no replacement placed
    assert len(gateway.open_orders) == 1


def test_graceful_close_open_order_cancel_confirms() -> None:
    clock = FakeClock()
    gateway = FakeGateway(cancel_confirms=True)
    engine = ExecutionEngine(clock=clock, sleeper=clock.sleep)

    engine.on_epoch_start(epoch_id=1)
    order_id = engine.place_entry_order(gateway, token_id="UP", proposed_price=0.50, size=10, limit_max=0.60)
    assert order_id is not None

    ok, reason = engine.graceful_close_open_order(gateway)
    assert ok is True
    assert reason == "CANCELED"
    assert engine.open_order_id is None
