from __future__ import annotations

import multiprocessing as mp

from src.v24.recorder_client import RecorderClient


def test_flatten_before_enqueue() -> None:
    queue: mp.Queue = mp.Queue(maxsize=10)
    client = RecorderClient(queue, enabled=True, strategy_id="s1", mode="phase2")
    payload = {
        "timestamps": 100,
        "decision": "ENTER_UP",
        "tokenIds": {"UP": "u", "DOWN": "d"},
        "execution_actions": [{"action": "place", "order_id": "o1", "meta": {"x": 1}}],
    }
    client.emit_tick_snapshot(payload)
    item = queue.get(timeout=1.0)
    assert item["event_type"] == "tick_snapshot"
    assert item["tokenIds_UP"] == "u"
    assert item["execution_actions_0_meta_x"] == 1
    assert client.stats.flatten_error_total == 0

