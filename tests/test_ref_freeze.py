from src.execution import ExecutionEngine
from src.model import toxic_move


class FakeClock:
    def __init__(self) -> None:
        self.t = 0.0

    def __call__(self) -> float:
        return self.t

    def sleep(self, seconds: float) -> None:
        self.t += seconds


class FakeGateway:
    def __init__(self) -> None:
        self.counter = 0
        self.open_orders: set[str] = set()

    def place_order(self, token_id: str, price: float, size: float, post_only: bool = True) -> str:
        self.counter += 1
        order_id = f"o{self.counter}"
        self.open_orders.add(order_id)
        return order_id

    def cancel_order(self, order_id: str) -> bool:
        self.open_orders.discard(order_id)
        return True

    def is_order_open(self, order_id: str) -> bool:
        return order_id in self.open_orders


def test_toxic_threshold_uses_buffer_vol_only_not_delta_oracle() -> None:
    # raw = 0.5*40 = 20, and clamp should keep 20.
    assert toxic_move(buffer_vol=40.0, toxic_floor=20.0, toxic_cap=120.0) == 20.0


def test_ref_price_frozen_during_chasing_and_replacing() -> None:
    clock = FakeClock()
    gateway = FakeGateway()
    engine = ExecutionEngine(clock=clock, sleeper=clock.sleep, min_order_alive_ms=500)

    engine.on_epoch_start(epoch_id=1)
    frozen = engine.freeze_toxic_reference(direction="UP", ref_price=100_000.0, buffer_vol=40.0)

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
    assert out.replaced is True

    assert engine.frozen_toxic_ref is not None
    assert engine.frozen_toxic_ref.ref_price == frozen.ref_price
    assert engine.frozen_toxic_ref.kill_level == frozen.kill_level
