from __future__ import annotations

import json
from dataclasses import asdict
from pathlib import Path
from typing import Any

from .types import CalibrationSpec, CandidateScore, ParamSet, RobustScore


def write_env_file(path: Path, params: ParamSet, *, header: str) -> None:
    lines = [f"# {header}"]
    for key, value in params.to_env_map().items():
        lines.append(f"{key}={value}")
    path.write_text("\n".join(lines) + "\n")


def write_markdown_report(
    path: Path,
    *,
    spec: CalibrationSpec,
    qa_report: dict[str, Any],
    baseline: CandidateScore,
    selected: CandidateScore,
    selected_robust: RobustScore | None,
    downgraded_window: bool,
    no_feasible_candidates: bool = False,
) -> None:
    baseline_val = baseline.validate_metrics
    selected_val = selected.validate_metrics

    fill_lift_pct = _pct_change(selected_val.fill_count, baseline_val.fill_count)
    buffer_blocker_before = baseline_val.blocker_reason_counts.get("INSIDE_BUFFER", 0)
    buffer_blocker_after = selected_val.blocker_reason_counts.get("INSIDE_BUFFER", 0)

    lines: list[str] = []
    lines.append("# Calibration Report")
    lines.append("")
    lines.append("## Summary")
    lines.append(
        "- Objective: maximize fills under enter rate constraint ["
        f"{spec.enter_low:.2%}, {spec.enter_high:.2%}] on validation set."
    )
    lines.append(f"- Window hours used: {qa_report.get('window_hours_used')}")
    lines.append(f"- Window downgraded to 48h: {'yes' if downgraded_window else 'no'}")
    lines.append(f"- No feasible candidate found: {'yes' if no_feasible_candidates else 'no'}")
    lines.append(f"- Valid replay ticks: {qa_report.get('valid_ticks', 0)}")
    lines.append(f"- Fill improvement vs baseline: {fill_lift_pct}")
    lines.append(
        "- INSIDE_BUFFER blockers: "
        f"{buffer_blocker_before} -> {buffer_blocker_after}"
    )
    lines.append("")

    lines.append("## Selected Parameters")
    for key, value in selected.params.to_env_map().items():
        lines.append(f"- `{key}` = `{value}`")
    lines.append("")

    lines.append("## Validation Metrics")
    lines.append(
        "- Baseline: "
        f"enter_rate={baseline_val.enter_rate:.4f}, fills={baseline_val.fill_count}, "
        f"q_exec_finite_rate={baseline_val.q_exec_finite_rate:.4f}, "
        f"blocker_ratio={baseline_val.blocker_ratio:.4f}"
    )
    lines.append(
        "- Selected: "
        f"enter_rate={selected_val.enter_rate:.4f}, fills={selected_val.fill_count}, "
        f"q_exec_finite_rate={selected_val.q_exec_finite_rate:.4f}, "
        f"blocker_ratio={selected_val.blocker_ratio:.4f}"
    )

    if selected_robust is not None:
        lines.append("")
        lines.append("## Robustness")
        lines.append(f"- robust_score={selected_robust.robust_score:.4f}")
        lines.append(f"- mean_fill_count={selected_robust.mean_fill_count:.4f}")
        lines.append(f"- std_fill_count={selected_robust.std_fill_count:.4f}")
        lines.append(f"- mean_enter_rate={selected_robust.mean_enter_rate:.4f}")
        lines.append(f"- std_enter_rate={selected_robust.std_enter_rate:.4f}")
        lines.append(f"- stress_penalty={selected_robust.stress_penalty:.4f}")

    lines.append("")
    lines.append("## QA")
    for key, value in qa_report.items():
        lines.append(f"- {key}: {value}")

    path.write_text("\n".join(lines) + "\n")


def build_slack_summary(
    *,
    spec: CalibrationSpec,
    baseline: CandidateScore,
    selected: CandidateScore,
    downgraded_window: bool,
    no_feasible_candidates: bool = False,
) -> str:
    b = baseline.validate_metrics
    s = selected.validate_metrics

    lines = ["BTC Calibration Summary"]
    lines.append(f"window_hours={spec.window_hours} downgraded_to_48h={str(downgraded_window).lower()}")
    lines.append(f"no_feasible_candidates={str(no_feasible_candidates).lower()}")
    lines.append(f"enter_target=[{spec.enter_low:.2f},{spec.enter_high:.2f}] objective={spec.objective}")
    lines.append(
        "baseline: "
        f"enter_rate={b.enter_rate:.4f} fills={b.fill_count} blocker_ratio={b.blocker_ratio:.4f}"
    )
    lines.append(
        "selected: "
        f"enter_rate={s.enter_rate:.4f} fills={s.fill_count} blocker_ratio={s.blocker_ratio:.4f}"
    )
    lines.append("top_params: " + ", ".join(f"{k}={v}" for k, v in selected.params.to_env_map().items()))
    return "\n".join(lines)


def candidate_to_json(score: CandidateScore) -> dict[str, Any]:
    return asdict(score)


def robust_to_json(score: RobustScore) -> dict[str, Any]:
    return asdict(score)


def write_json(path: Path, payload: Any) -> None:
    path.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n")


def _pct_change(new: float, base: float) -> str:
    if base == 0:
        return "n/a"
    return f"{((new - base) / abs(base)) * 100.0:.2f}%"
