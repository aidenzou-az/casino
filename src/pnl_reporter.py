from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

from .pnl import PnLTracker, utc_day
from .slack_reporter import SlackWebhookSink


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="PnL reporter for paper/live bot logs")
    sub = parser.add_subparsers(dest="command", required=True)

    snapshot = sub.add_parser("snapshot", help="Build PnL snapshot from a bot log")
    snapshot.add_argument("--bot-log", type=Path, required=True)
    snapshot.add_argument("--out", type=Path, default=None)
    snapshot.add_argument("--md", type=Path, default=None)

    daily = sub.add_parser("daily", help="Build daily PnL report for a UTC day")
    daily.add_argument("--bot-log", type=Path, required=True)
    daily.add_argument("--date", type=str, required=True, help="UTC date, e.g. 2026-02-12")
    daily.add_argument("--out", type=Path, default=None)
    daily.add_argument("--md", type=Path, default=None)
    daily.add_argument("--slack-webhook", type=str, default="")

    compare = sub.add_parser("compare", help="Compare PnL snapshots from two bot logs")
    compare.add_argument("--left", type=Path, required=True)
    compare.add_argument("--right", type=Path, required=True)
    compare.add_argument("--out", type=Path, default=None)
    compare.add_argument("--md", type=Path, default=None)

    return parser.parse_args()


def load_epoch_rows(path: Path) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    if not path.exists():
        return rows

    for line in path.read_text().splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            row = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(row, dict):
            continue
        if row.get("event_type") != "epoch":
            continue
        rows.append(row)

    rows.sort(key=lambda x: int(x.get("timestamps") or 0))
    return rows


def build_tracker(rows: list[dict[str, Any]]) -> tuple[PnLTracker, int | None, int | None]:
    tracker = PnLTracker()
    first_ts = None
    last_ts = None

    for row in rows:
        ts = int(row.get("timestamps") or 0)
        if first_ts is None:
            first_ts = ts
        last_ts = ts

        tracker.ingest_tick(row, ts)
        tracker.settle_until(ts)

    if last_ts is not None:
        tracker.settle_until(last_ts)

    return tracker, first_ts, last_ts


def snapshot_report(path: Path) -> dict[str, Any]:
    rows = load_epoch_rows(path)
    tracker, first_ts, last_ts = build_tracker(rows)

    now_ts = last_ts or 0
    overall = tracker.overall_report(now_ts=now_ts)

    days = sorted({utc_day(int(row.get("timestamps") or 0)) for row in rows})
    by_day = [tracker.day_report(day, now_ts=now_ts, closed=True) for day in days]

    return {
        "bot_log": str(path),
        "rows": len(rows),
        "first_ts": first_ts,
        "last_ts": last_ts,
        "overall": overall,
        "by_day": by_day,
    }


def daily_report(path: Path, day: str) -> dict[str, Any]:
    rows = load_epoch_rows(path)
    tracker, first_ts, last_ts = build_tracker(rows)

    now_ts = last_ts or 0
    day_payload = tracker.day_report(day, now_ts=now_ts, closed=True)

    return {
        "bot_log": str(path),
        "rows": len(rows),
        "first_ts": first_ts,
        "last_ts": last_ts,
        "daily_pnl_report": day_payload,
    }


def compare_report(left_path: Path, right_path: Path) -> dict[str, Any]:
    left = snapshot_report(left_path)
    right = snapshot_report(right_path)

    l = left["overall"]
    r = right["overall"]

    return {
        "left": left,
        "right": right,
        "diff": {
            "realized_pnl": float(r.get("realized_pnl") or 0.0) - float(l.get("realized_pnl") or 0.0),
            "roi_on_cost": float(r.get("roi_on_cost") or 0.0) - float(l.get("roi_on_cost") or 0.0),
            "win_rate": float(r.get("win_rate") or 0.0) - float(l.get("win_rate") or 0.0),
            "settled_fills": int(r.get("settled_fills") or 0) - int(l.get("settled_fills") or 0),
            "unresolved_fills": int(r.get("unresolved_fills") or 0) - int(l.get("unresolved_fills") or 0),
        },
    }


def write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n")


def write_markdown(path: Path, payload: dict[str, Any], mode: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)

    if mode == "snapshot":
        overall = payload.get("overall", {})
        lines = [
            "# PnL Snapshot",
            "",
            f"- Bot log: `{payload.get('bot_log')}`",
            f"- Rows: `{payload.get('rows')}`",
            f"- Settled fills: `{overall.get('settled_fills')}`",
            f"- Realized PnL: `{overall.get('realized_pnl')}`",
            f"- ROI on cost: `{overall.get('roi_on_cost')}`",
            f"- Win rate: `{overall.get('win_rate')}`",
            f"- Unresolved fills: `{overall.get('unresolved_fills')}`",
        ]
        path.write_text("\n".join(lines) + "\n")
        return

    if mode == "daily":
        report = payload.get("daily_pnl_report", {})
        lines = [
            "# Daily PnL Report",
            "",
            f"- Day: `{report.get('day')}`",
            f"- Settled fills: `{report.get('settled_fills')}`",
            f"- Wins/Losses/Pushes: `{report.get('wins')}/{report.get('losses')}/{report.get('pushes')}`",
            f"- Win rate: `{report.get('win_rate')}`",
            f"- Gross cost: `{report.get('gross_cost')}`",
            f"- Payout: `{report.get('payout')}`",
            f"- Fee cost: `{report.get('fee_cost')}`",
            f"- Realized PnL: `{report.get('realized_pnl')}`",
            f"- ROI on cost: `{report.get('roi_on_cost')}`",
            f"- Unresolved fills: `{report.get('unresolved_fills')}`",
            f"- Unresolved cost: `{report.get('unresolved_cost')}`",
        ]
        path.write_text("\n".join(lines) + "\n")
        return

    if mode == "compare":
        diff = payload.get("diff", {})
        lines = [
            "# PnL Compare",
            "",
            f"- realized_pnl diff (right-left): `{diff.get('realized_pnl')}`",
            f"- roi_on_cost diff: `{diff.get('roi_on_cost')}`",
            f"- win_rate diff: `{diff.get('win_rate')}`",
            f"- settled_fills diff: `{diff.get('settled_fills')}`",
            f"- unresolved_fills diff: `{diff.get('unresolved_fills')}`",
        ]
        path.write_text("\n".join(lines) + "\n")
        return

    path.write_text("# Report\n")


def main() -> None:
    args = parse_args()

    if args.command == "snapshot":
        payload = snapshot_report(args.bot_log)
        if args.out is not None:
            write_json(args.out, payload)
        if args.md is not None:
            write_markdown(args.md, payload, mode="snapshot")
        print(json.dumps(payload, ensure_ascii=False))
        return

    if args.command == "daily":
        payload = daily_report(args.bot_log, args.date)
        if args.out is not None:
            write_json(args.out, payload)
        if args.md is not None:
            write_markdown(args.md, payload, mode="daily")

        if args.slack_webhook:
            sink = SlackWebhookSink(webhook_url=args.slack_webhook, enabled=True)
            sink.publish("daily_pnl_report", payload["daily_pnl_report"])

        print(json.dumps(payload, ensure_ascii=False))
        return

    if args.command == "compare":
        payload = compare_report(args.left, args.right)
        if args.out is not None:
            write_json(args.out, payload)
        if args.md is not None:
            write_markdown(args.md, payload, mode="compare")
        print(json.dumps(payload, ensure_ascii=False))
        return


if __name__ == "__main__":
    main()
