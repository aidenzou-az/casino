from __future__ import annotations

import json
from pathlib import Path
from typing import Any


def write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def build_slack_summary(*, window_hours: int, report: dict[str, Any]) -> str:
    backtest = report.get("backtest") or {}
    funnel = report.get("funnel") or {}
    lines = [
        "V2.4 Research Harness 报告",
        f"- Window: {window_hours}h",
        f"- Valid ticks: {backtest.get('valid_ticks', 0)}",
        f"- Enter rate: {backtest.get('enter_rate', 0.0):.2%}",
        f"- Avg headroom: {backtest.get('avg_headroom', 0.0):.4f}",
        f"- INSIDE_BUFFER ratio: {funnel.get('inside_ratio', 0.0):.2%}",
        f"- Q_EXEC_ABOVE_LIMIT ratio: {funnel.get('qexec_ratio', 0.0):.2%}",
    ]
    return "\n".join(lines)

