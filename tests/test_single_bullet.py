from src.execution import ExecutionEngine


class FakeGateway:
    def __init__(self) -> None:
        self.counter = 0
        self.open_orders: set[str] = set()

    def place_order(self, token_id: str, price: float, size: float, post_only: bool = True) -> str:
        self.counter += 1
        return f"o{self.counter}"

    def cancel_order(self, order_id: str) -> bool:
        self.open_orders.discard(order_id)
        return True

    def is_order_open(self, order_id: str) -> bool:
        return order_id in self.open_orders


def test_single_bullet_locks_only_after_open_confirmation() -> None:
    engine = ExecutionEngine()
    gateway = FakeGateway()

    engine.on_epoch_start(epoch_id=1)
    order_id = engine.place_entry_order(
        gateway,
        token_id="UP",
        proposed_price=0.55,
        size=10,
        limit_max=0.60,
    )

    assert order_id is not None
    assert engine.epoch_has_confirmed_entry is False

    gateway.open_orders.add(order_id)
    assert engine.confirm_open(gateway) is True
    assert engine.epoch_has_confirmed_entry is True


def test_rejected_order_does_not_lock_epoch() -> None:
    engine = ExecutionEngine()
    gateway = FakeGateway()

    engine.on_epoch_start(epoch_id=1)
    order_id = engine.place_entry_order(
        gateway,
        token_id="UP",
        proposed_price=0.55,
        size=10,
        limit_max=0.60,
    )
    assert order_id is not None

    # Not in open_orders => not confirmed.
    assert engine.confirm_open(gateway) is False
    assert engine.epoch_has_confirmed_entry is False

    retry = engine.place_entry_order(
        gateway,
        token_id="UP",
        proposed_price=0.54,
        size=10,
        limit_max=0.60,
    )
    assert retry is not None
