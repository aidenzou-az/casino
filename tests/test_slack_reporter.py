from src.slack_reporter import build_slack_payload
from src.slack_reporter import SlackWebhookSink


def test_build_epoch_slack_payload_readable() -> None:
    payload = build_slack_payload(
        "epoch_report",
        {
            "closed": True,
            "discovered_slug": "btc-updown-15m-1770881400",
            "epoch_end": 1_770_881_400,
            "ticks": 120,
            "entries": 3,
            "fills": 2,
            "cancels": 1,
            "replaces": 4,
            "safe_mode_events": 0,
            "avg_spread": 0.0123,
            "avg_q_exec": 0.48,
            "avg_limit_max": 0.51,
            "avg_sigma_used": 0.00042,
            "avg_risk_usdc": 18.2,
            "avg_shares_final": 31.7,
            "edge_bucket_counts": {"low": 5, "mid": 3, "high": 1},
            "sizer_reason_counts": {"PASS": 3, "ABORT_Q_EXEC_ABOVE_LIMIT_MAX_AFTER_RETRY": 1},
            "decision_counts": {"ABORT": 10, "ENTER_UP": 3},
            "blocker_reason_counts": {"NO_DEPTH_FOR_SIZE": 7, "INSIDE_BUFFER": 5},
            "action_counts": {"place": 3, "fill": 2},
            "first_ts": 1_770_881_000,
            "last_ts": 1_770_881_390,
            "coverage_pct": 65.0,
            "drop_total": 4,
            "max_consecutive_drop": 2,
            "queue_depth_p95": 1.0,
            "consume_latency_p95": 220.0,
            "staleness_p95_ms": 900.0,
            "timeout_count": 1,
            "comparability_degraded": True,
        },
    )

    assert "text" in payload
    assert "blocks" in payload
    assert any(block.get("type") == "header" for block in payload["blocks"])
    assert "结论" in payload["blocks"][1]["text"]["text"]
    assert "Top阻塞原因" in payload["blocks"][3]["text"]["text"]
    assert any("仓位层摘要" in block.get("text", {}).get("text", "") for block in payload["blocks"])
    assert any("消费与可比性" in block.get("text", {}).get("text", "") for block in payload["blocks"])


def test_build_daily_slack_payload_readable() -> None:
    payload = build_slack_payload(
        "daily_report",
        {
            "closed": True,
            "day": "2026-02-12",
            "ticks": 86400,
            "epochs_seen": 96,
            "entries": 12,
            "fills": 6,
            "cancels": 7,
            "replaces": 9,
            "safe_mode_events": 1,
            "decision_counts": {"ABORT": 500, "ENTER_UP": 8, "ENTER_DOWN": 4},
            "blocker_reason_counts": {"Q_EXEC_ABOVE_LIMIT_MAX": 300, "INSIDE_BUFFER": 200},
            "action_counts": {"place": 12, "fill": 6},
        },
    )

    assert "text" in payload
    assert "blocks" in payload
    assert any(block.get("type") == "header" for block in payload["blocks"])
    assert "结论" in payload["blocks"][1]["text"]["text"]
    assert "建议" in payload["blocks"][4]["text"]["text"]


def test_build_daily_pnl_slack_payload_readable() -> None:
    payload = build_slack_payload(
        "daily_pnl_report",
        {
            "closed": True,
            "day": "2026-02-12",
            "settled_fills": 12,
            "wins": 7,
            "losses": 5,
            "pushes": 0,
            "win_rate": 0.5833,
            "gross_cost": 123.45,
            "payout": 136.0,
            "fee_cost": 0.35,
            "realized_pnl": 12.2,
            "roi_on_cost": 0.0988,
            "unresolved_fills": 2,
            "unresolved_cost": 7.5,
        },
    )

    assert "text" in payload
    assert "blocks" in payload
    assert any(block.get("type") == "header" for block in payload["blocks"])
    assert "已结算收益" in payload["blocks"][1]["text"]["text"]
    assert "现金流拆解" in payload["blocks"][3]["text"]["text"]


def test_slack_sink_skips_non_closed_daily_push(monkeypatch) -> None:
    called = {"n": 0}

    class DummyResp:
        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, tb):
            return False

    def fake_urlopen(*args, **kwargs):
        called["n"] += 1
        return DummyResp()

    monkeypatch.setattr("src.slack_reporter.urlopen", fake_urlopen)
    sink = SlackWebhookSink(webhook_url="https://hooks.slack.com/services/test/test/test", enabled=True)
    sink.publish("daily_report", {"closed": False, "day": "2026-02-12"})
    assert called["n"] == 0

    sink.publish("daily_report", {"closed": True, "day": "2026-02-12"})
    assert called["n"] == 1

    sink.publish("daily_pnl_report", {"closed": False, "day": "2026-02-12"})
    assert called["n"] == 1

    sink.publish("daily_pnl_report", {"closed": True, "day": "2026-02-12"})
    assert called["n"] == 2
