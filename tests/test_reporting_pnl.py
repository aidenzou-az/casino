from __future__ import annotations

import json
from pathlib import Path

from src.logger import JsonlLogger
from src.reporting import ReportGenerator


def _read_rows(path: Path) -> list[dict]:
    if not path.exists():
        return []
    rows: list[dict] = []
    for line in path.read_text().splitlines():
        rows.append(json.loads(line))
    return rows


def test_daily_pnl_report_emitted_on_day_rollover(tmp_path: Path) -> None:
    report_path = tmp_path / "reports.jsonl"
    reporter = ReportGenerator(JsonlLogger(report_path))

    reporter.ingest_tick(
        {
            "timestamps": 1_770_940_799,
            "epoch_end": 1_770_940_800,
            "strike": 100.0,
            "P_now": 101.0,
            "Est_Maker_Friction": 0.0,
            "decision": "ENTER_UP",
            "decision_reason": "PASS",
            "execution_actions": [
                {"action": "place", "order_id": "paper-1", "direction": "UP", "token_id": "up"},
                {"action": "fill", "order_id": "paper-1", "price": 0.6, "size": 10.0},
            ],
            "discovered_slug": "btc-updown-15m-1770940800",
        },
        ts=1_770_940_799,
    )

    reporter.ingest_tick(
        {
            "timestamps": 1_770_940_801,
            "epoch_end": 1_770_941_700,
            "strike": 100.0,
            "P_now": 99.0,
            "decision": "NO_TRADE_ZONE",
            "decision_reason": "INSIDE_BUFFER",
            "execution_actions": [],
            "discovered_slug": "btc-updown-15m-1770941700",
        },
        ts=1_770_940_801,
    )

    rows = _read_rows(report_path)
    daily = [r for r in rows if r.get("event_type") == "daily_report"]
    daily_pnl = [r for r in rows if r.get("event_type") == "daily_pnl_report"]

    assert len(daily) == 1
    assert len(daily_pnl) == 1
    assert daily_pnl[0]["day"] == "2026-02-12"
    assert daily_pnl[0]["closed"] is True
    assert daily_pnl[0]["settled_fills"] == 1
    assert daily_pnl[0]["realized_pnl"] > 0
