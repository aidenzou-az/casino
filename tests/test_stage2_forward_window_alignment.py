from __future__ import annotations

import json
from pathlib import Path

from src.v24.evaluator import evaluate_stage_gate


def _write(path: Path, rows: list[dict]) -> None:
    with path.open("w", encoding="utf-8") as f:
        for row in rows:
            f.write(json.dumps(row) + "\n")


def test_stage2_forward_window_alignment_ignores_out_of_window_rows(tmp_path: Path) -> None:
    champion_log = tmp_path / "champion.jsonl"
    challenger_log = tmp_path / "challenger.jsonl"

    champion_rows = [
        {
            "event_type": "epoch",
            "timestamps": 1010,
            "epoch_end": 1020,
            "strike": 100.0,
            "P_now": 120.0,
            "decision": "ENTER_UP",
            "execution_state": "IDLE",
            "Q_exec_size": 0.6,
            "execution_actions": [
                {"action": "place", "order_id": "c1", "direction": "UP", "token_id": "u"},
                {"action": "fill", "order_id": "c1", "price": 0.6, "size": 1.0},
            ],
        }
    ]
    challenger_rows = [
        {
            "event_type": "epoch",
            "timestamps": 1010,
            "epoch_end": 1020,
            "strike": 100.0,
            "P_now": 120.0,
            "decision": "ENTER_UP",
            "execution_state": "IDLE",
            "Q_exec_size": 0.5,
            "execution_actions": [
                {"action": "place", "order_id": "s1", "direction": "UP", "token_id": "u"},
                {"action": "fill", "order_id": "s1", "price": 0.5, "size": 1.0},
            ],
        },
        {
            "event_type": "epoch",
            "timestamps": 2000,
            "epoch_end": 2010,
            "strike": 100.0,
            "P_now": 80.0,
            "decision": "SAFE_MODE",
            "decision_reason": "UNIT_ERROR:spread must be in [0,1], got inf",
            "execution_state": "IDLE",
            "execution_actions": [],
        },
    ]
    _write(champion_log, champion_rows)
    _write(challenger_log, challenger_rows)

    res = evaluate_stage_gate(
        stage="stage2_forward_legacy",
        champion_log=champion_log,
        challenger_log=challenger_log,
        window_start_ts=1000,
        window_end_ts=1100,
        pnl_ratio_min=0.98,
        dd_tolerance_ratio=1.05,
        fill_rate_floor_ratio=0.8,
        enforce_safety=True,
    )
    assert res.pass_bool is True

