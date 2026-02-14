from __future__ import annotations

import json
from pathlib import Path

from src.pnl_reporter import compare_report, daily_report, snapshot_report


def _write_rows(path: Path, rows: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as f:
        for row in rows:
            f.write(json.dumps(row) + "\n")


def _base_rows(outcome_up: bool) -> list[dict]:
    row1 = {
        "event_type": "epoch",
        "timestamps": 110,
        "epoch_end": 120,
        "strike": 100.0,
        "P_now": 100.2,
        "Est_Maker_Friction": 0.0,
        "execution_actions": [
            {"action": "place", "order_id": "paper-1", "direction": "UP", "token_id": "up"},
            {"action": "fill", "order_id": "paper-1", "price": 0.6, "size": 10.0},
        ],
    }
    row2 = {
        "event_type": "epoch",
        "timestamps": 121,
        "epoch_end": 120,
        "strike": 100.0,
        "P_now": 101.0 if outcome_up else 99.0,
        "execution_actions": [],
    }
    return [row1, row2]


def test_snapshot_and_daily_report(tmp_path: Path) -> None:
    log_path = tmp_path / "bot.jsonl"
    _write_rows(log_path, _base_rows(outcome_up=True))

    snap = snapshot_report(log_path)
    assert snap["overall"]["settled_fills"] == 1
    assert snap["overall"]["realized_pnl"] > 0

    daily = daily_report(log_path, "1970-01-01")
    assert daily["daily_pnl_report"]["settled_fills"] == 1


def test_compare_report(tmp_path: Path) -> None:
    left = tmp_path / "left.jsonl"
    right = tmp_path / "right.jsonl"

    _write_rows(left, _base_rows(outcome_up=False))
    _write_rows(right, _base_rows(outcome_up=True))

    cmp_payload = compare_report(left, right)
    assert cmp_payload["diff"]["realized_pnl"] > 0
