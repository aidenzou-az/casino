from __future__ import annotations

import json
from pathlib import Path

from src.v24.evaluator import compare_champion_challenger


def _write_epoch_log(path: Path, rows: list[dict]) -> None:
    with path.open("w", encoding="utf-8") as f:
        for row in rows:
            f.write(json.dumps(row) + "\n")


def test_challenger_parallel_eval(tmp_path: Path) -> None:
    champ = tmp_path / "champion.jsonl"
    chall = tmp_path / "challenger.jsonl"

    champion_rows = [
        {
            "event_type": "epoch",
            "timestamps": 900,
            "epoch_end": 1000,
            "strike": 100.0,
            "P_now": 120.0,
            "execution_state": "IDLE",
            "execution_actions": [
                {"action": "place", "order_id": "c1", "direction": "UP", "token_id": "u"},
                {"action": "fill", "order_id": "c1", "price": 0.6, "size": 1.0},
            ],
        },
        {
            "event_type": "epoch",
            "timestamps": 901,
            "epoch_end": 1100,
            "strike": 100.0,
            "P_now": 90.0,
            "execution_state": "IDLE",
            "execution_actions": [
                {"action": "place", "order_id": "c2", "direction": "UP", "token_id": "u"},
                {"action": "fill", "order_id": "c2", "price": 0.6, "size": 1.0},
            ],
        },
    ]
    challenger_rows = [
        {
            "event_type": "epoch",
            "timestamps": 900,
            "epoch_end": 1000,
            "strike": 100.0,
            "P_now": 120.0,
            "execution_state": "IDLE",
            "execution_actions": [
                {"action": "place", "order_id": "s1", "direction": "UP", "token_id": "u"},
                {"action": "fill", "order_id": "s1", "price": 0.6, "size": 1.0},
            ],
        },
        {
            "event_type": "epoch",
            "timestamps": 901,
            "epoch_end": 1100,
            "strike": 100.0,
            "P_now": 120.0,
            "execution_state": "IDLE",
            "execution_actions": [
                {"action": "place", "order_id": "s2", "direction": "UP", "token_id": "u"},
                {"action": "fill", "order_id": "s2", "price": 0.6, "size": 1.0},
            ],
        },
    ]
    _write_epoch_log(champ, champion_rows)
    _write_epoch_log(chall, challenger_rows)

    decision = compare_champion_challenger(
        champion_log=champ,
        challenger_log=chall,
        pnl_ratio_min=1.05,
        require_dd_improvement=True,
    )
    assert decision.should_promote is True
    assert decision.winner == "challenger"
