from __future__ import annotations

import json
from pathlib import Path

from src.v24.evaluator import evaluate_stage15_sanity


def _write(path: Path, rows: list[dict]) -> None:
    with path.open("w", encoding="utf-8") as f:
        for row in rows:
            f.write(json.dumps(row) + "\n")


def test_stage15_sanity_fuse_rejects_unit_error(tmp_path: Path) -> None:
    champion_log = tmp_path / "champion.jsonl"
    challenger_log = tmp_path / "challenger.jsonl"
    base_row = {
        "event_type": "epoch",
        "timestamps": 1000,
        "epoch_end": 1100,
        "strike": 100.0,
        "P_now": 120.0,
        "decision": "ENTER_UP",
        "execution_state": "IDLE",
        "execution_actions": [
            {"action": "place", "order_id": "o1", "direction": "UP", "token_id": "u"},
            {"action": "fill", "order_id": "o1", "price": 0.6, "size": 1.0},
        ],
    }
    _write(champion_log, [base_row])
    _write(challenger_log, [{**base_row, "decision_reason": "UNIT_ERROR:spread must be in [0,1], got inf"}])

    result = evaluate_stage15_sanity(
        champion_log=champion_log,
        challenger_log=challenger_log,
        window_start_ts=900,
        window_end_ts=1200,
        pnl_floor_ratio=0.70,
    )
    assert result.pass_bool is False
    assert result.reason == "unit_error_fuse"

