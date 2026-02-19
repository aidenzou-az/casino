from __future__ import annotations

import json
from pathlib import Path

from src.v24.evaluator import evaluate_stage_gate


def _write(path: Path, rows: list[dict]) -> None:
    with path.open("w", encoding="utf-8") as f:
        for row in rows:
            f.write(json.dumps(row) + "\n")


def test_stage2_gate_balanced_profile_fill_rate_floor() -> None:
    tmp = Path("logs/test_stage2_gate")
    tmp.mkdir(parents=True, exist_ok=True)
    champion_log = tmp / "champion.jsonl"
    challenger_log = tmp / "challenger.jsonl"

    champion_rows = []
    for i in range(2):
        champion_rows.append(
            {
                "event_type": "epoch",
                "timestamps": 1000 + i,
                "epoch_end": 1010 + i,
                "strike": 100.0,
                "P_now": 120.0,
                "decision": "ENTER_UP",
                "execution_state": "IDLE",
                "Q_exec_size": 0.6,
                "execution_actions": [
                    {"action": "place", "order_id": f"c{i}", "direction": "UP", "token_id": "u"},
                    {"action": "fill", "order_id": f"c{i}", "price": 0.6, "size": 1.0},
                ],
            }
        )
    challenger_rows = [
        {
            "event_type": "epoch",
            "timestamps": 1000,
            "epoch_end": 1010,
            "strike": 100.0,
            "P_now": 120.0,
            "decision": "ENTER_UP",
            "execution_state": "IDLE",
            "Q_exec_size": 0.4,
            "execution_actions": [
                {"action": "place", "order_id": "s0", "direction": "UP", "token_id": "u"},
                {"action": "fill", "order_id": "s0", "price": 0.4, "size": 1.0},
            ],
        },
        {
            "event_type": "epoch",
            "timestamps": 1001,
            "epoch_end": 1011,
            "strike": 100.0,
            "P_now": 120.0,
            "decision": "ENTER_UP",
            "execution_state": "IDLE",
            "Q_exec_size": 0.4,
            "execution_actions": [
                {"action": "place", "order_id": "s1", "direction": "UP", "token_id": "u"},
            ],
        },
    ]
    _write(champion_log, champion_rows)
    _write(challenger_log, challenger_rows)

    result = evaluate_stage_gate(
        stage="stage2_forward_legacy",
        champion_log=champion_log,
        challenger_log=challenger_log,
        window_start_ts=900,
        window_end_ts=2000,
        pnl_ratio_min=0.98,
        dd_tolerance_ratio=1.05,
        fill_rate_floor_ratio=0.80,
        enforce_safety=True,
    )
    assert result.pass_bool is False
    assert "fill_rate_floor_failed" in result.reason

