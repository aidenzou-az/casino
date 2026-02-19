from __future__ import annotations

import json
from pathlib import Path

from src.v24.evaluator import compare_champion_challenger


def _write(path: Path, rows: list[dict]) -> None:
    with path.open("w", encoding="utf-8") as f:
        for row in rows:
            f.write(json.dumps(row) + "\n")


def test_promotion_gate_rejects_safety_violation(tmp_path: Path) -> None:
    champ = tmp_path / "champion.jsonl"
    chall = tmp_path / "challenger.jsonl"

    common_row = {
        "event_type": "epoch",
        "timestamps": 900,
        "epoch_end": 1000,
        "strike": 100.0,
        "P_now": 120.0,
        "execution_state": "IDLE",
        "execution_actions": [
            {"action": "place", "order_id": "a1", "direction": "UP", "token_id": "u"},
            {"action": "fill", "order_id": "a1", "price": 0.6, "size": 1.0},
        ],
    }
    _write(champ, [common_row])
    _write(
        chall,
        [
            {
                **common_row,
                "decision_reason": "UNIT_ERROR:spread must be in [0,1], got inf",
            }
        ],
    )

    decision = compare_champion_challenger(
        champion_log=champ,
        challenger_log=chall,
        pnl_ratio_min=1.05,
        require_dd_improvement=False,
    )
    assert decision.should_promote is False
    assert decision.winner == "champion"
    assert decision.reason == "challenger_failed_safety_constraints"
