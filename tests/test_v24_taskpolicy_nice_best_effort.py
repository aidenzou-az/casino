from __future__ import annotations

from src.v24.runtime_qos import apply_taskpolicy_background, lower_process_priority


def test_taskpolicy_and_nice_best_effort() -> None:
    ok_nice, _ = lower_process_priority(0)
    assert ok_nice is True

    ok_taskpolicy, reason = apply_taskpolicy_background(-1)
    assert ok_taskpolicy is False
    assert reason

