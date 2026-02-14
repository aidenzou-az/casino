import json
from pathlib import Path

from src.logger import JsonlLogger
from src.reporting import ReportGenerator


def _read_rows(path: Path) -> list[dict]:
    rows: list[dict] = []
    if not path.exists():
        return rows
    for line in path.read_text().splitlines():
        rows.append(json.loads(line))
    return rows


def test_epoch_report_emitted_after_epoch_end(tmp_path: Path) -> None:
    report_path = tmp_path / "reports.jsonl"
    reporter = ReportGenerator(JsonlLogger(report_path))

    payload = {
        "timestamps": 1_770_881_000,
        "epoch_end": 1_770_881_100,
        "decision": "ENTER_UP",
        "execution_actions": [{"action": "place"}, {"action": "fill"}],
        "discovered_slug": "btc-updown-15m-1770880200",
    }

    reporter.ingest_tick(payload, ts=1_770_881_000)
    reporter.flush_closed_epochs(now_ts=1_770_881_099)
    assert _read_rows(report_path) == []

    reporter.flush_closed_epochs(now_ts=1_770_881_100)
    rows = _read_rows(report_path)
    assert len(rows) == 1
    assert rows[0]["event_type"] == "epoch_report"
    assert rows[0]["epoch_end"] == 1_770_881_100
    assert rows[0]["closed"] is True
    assert rows[0]["entries"] == 1
    assert rows[0]["fills"] == 1
    assert "avg_risk_usdc" in rows[0]
    assert "avg_shares_final" in rows[0]
    assert "edge_bucket_counts" in rows[0]
    assert "sizer_reason_counts" in rows[0]
    assert "drop_rate" in rows[0]
    assert "drop_total" in rows[0]
    assert "queue_depth_p95" in rows[0]
    assert "consume_latency_p95" in rows[0]
    assert "staleness_p95_ms" in rows[0]
    assert "comparability_degraded" in rows[0]


def test_daily_report_emitted_on_day_rollover(tmp_path: Path) -> None:
    report_path = tmp_path / "reports.jsonl"
    reporter = ReportGenerator(JsonlLogger(report_path))

    # 2026-02-12 23:59:59 UTC
    reporter.ingest_tick(
        {
            "timestamps": 1_770_940_799,
            "epoch_end": 1_770_940_800,
            "decision": "ABORT",
            "execution_actions": [],
            "discovered_slug": "btc-updown-15m-1770940800",
        },
        ts=1_770_940_799,
    )

    # 2026-02-13 00:00:01 UTC -> should flush previous day report.
    reporter.ingest_tick(
        {
            "timestamps": 1_770_940_801,
            "epoch_end": 1_770_941_700,
            "decision": "NO_TRADE_ZONE",
            "execution_actions": [],
            "discovered_slug": "btc-updown-15m-1770941700",
        },
        ts=1_770_940_801,
    )

    rows = _read_rows(report_path)
    daily = [r for r in rows if r.get("event_type") == "daily_report"]
    assert len(daily) == 1
    assert daily[0]["day"] == "2026-02-12"
    assert daily[0]["closed"] is True


def test_shutdown_flushes_partial_reports(tmp_path: Path) -> None:
    report_path = tmp_path / "reports.jsonl"
    reporter = ReportGenerator(JsonlLogger(report_path))

    reporter.ingest_tick(
        {
            "timestamps": 1_770_881_000,
            "epoch_end": 1_770_881_900,
            "decision": "ABORT",
            "execution_actions": [],
            "discovered_slug": "btc-updown-15m-1770881100",
        },
        ts=1_770_881_000,
    )

    reporter.flush_on_shutdown(now_ts=1_770_881_100)
    rows = _read_rows(report_path)
    event_types = [r["event_type"] for r in rows]
    assert "epoch_report" in event_types
    assert "daily_report" in event_types

    epoch_row = next(r for r in rows if r["event_type"] == "epoch_report")
    assert epoch_row["closed"] is False

    day_row = next(r for r in rows if r["event_type"] == "daily_report")
    assert day_row["closed"] is False
