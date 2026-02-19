from __future__ import annotations

import argparse
import json
import os
import signal
import subprocess
import sys
import time
from collections import deque
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import Any

from ..calibration.replay import parse_replay_tick, replay_with_params
from ..calibration.types import ParamSet
from ..config import BotConfig
from ..decision import DecisionOutcome
from ..logger import JsonlLogger
from .evaluator import (
    EvalMetrics,
    StageEvalResult,
    evaluate_stage_gate,
    load_metrics,
    stage_result_to_json,
)
from .runtime_qos import try_apply_taskpolicy_with_log


class PipelineState(str, Enum):
    IDLE = "IDLE"
    STAGE1_SHADOW_RUNNING = "STAGE1_SHADOW_RUNNING"
    STAGE1_EVAL = "STAGE1_EVAL"
    STAGE1_5_LEGACY_SANITY = "STAGE1_5_LEGACY_SANITY"
    STAGE2_FORWARD_LEGACY_RUNNING = "STAGE2_FORWARD_LEGACY_RUNNING"
    STAGE2_EVAL = "STAGE2_EVAL"
    PROMOTION_READY = "PROMOTION_READY"
    PROMOTED = "PROMOTED"
    REJECTED = "REJECTED"


@dataclass
class ChallengerRun:
    stage: str
    candidate_path: Path
    run_dir: Path
    challenger_log_path: Path
    process: subprocess.Popen[str] | None
    baseline_log_path: Path | None
    baseline_process: subprocess.Popen[str] | None
    window_start_ts: int
    window_end_ts: int
    deadline_ts: float
    stage1_result: dict[str, Any] | None = None
    stage15_result: dict[str, Any] | None = None
    stage2_result: dict[str, Any] | None = None


@dataclass
class ResearchRun:
    process: subprocess.Popen[str]
    started_at: float
    out_dir: Path


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="V2.4 hypervisor")
    parser.add_argument("--mode", type=str, default="observe", choices=["observe", "autopromote"])
    parser.add_argument("--runtime-config", type=Path, default=Path("configs/v24_runtime.json"))
    parser.add_argument("--once", action="store_true")
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    cfg = BotConfig.from_env()
    log = JsonlLogger(Path("logs/v24_hypervisor.jsonl"))
    runtime = _load_runtime_config(args.runtime_config)

    champion_log_path = Path(runtime.get("champion_log_path", "logs/v24_champion.jsonl"))
    champion = _start_bot_process(
        mode=runtime.get("champion_mode", "phase2"),
        log_path=champion_log_path,
        phase2_engine=str(runtime.get("champion_phase2_engine", "legacy")),
        shadow_enabled=bool(runtime.get("champion_shadow_enabled", False)),
        extra_env=runtime.get("champion_env", {}),
    )
    try_apply_taskpolicy_with_log(Path("logs/v24_hypervisor.jsonl"), champion.pid, role="champion")
    log.log("hypervisor", {"event": "champion_started", "pid": champion.pid, "mode": args.mode})

    state = PipelineState.IDLE
    active_run: ChallengerRun | None = None
    pending_candidates: deque[Path] = deque()
    research_run: ResearchRun | None = None
    next_wfo = time.time()
    promoted = False
    tick_sleep = 2.0

    try:
        while True:
            now = time.time()

            if champion.poll() is not None:
                log.log("hypervisor", {"event": "champion_restart", "reason": "process_exited"})
                champion = _start_bot_process(
                    mode=runtime.get("champion_mode", "phase2"),
                    log_path=champion_log_path,
                    phase2_engine=str(runtime.get("champion_phase2_engine", "legacy")),
                    shadow_enabled=bool(runtime.get("champion_shadow_enabled", False)),
                    extra_env=runtime.get("champion_env", {}),
                )
                try_apply_taskpolicy_with_log(Path("logs/v24_hypervisor.jsonl"), champion.pid, role="champion")

            if research_run is None and now >= next_wfo:
                research_run = _start_research_process(cfg=cfg, runtime=runtime)
                next_wfo = now + max(3600.0, cfg.wfo_interval_hours * 3600.0)
                log.log("hypervisor", {"event": "research_started", "pid": research_run.process.pid})
            elif research_run is not None and research_run.process.poll() is not None:
                candidate_path = _finish_research_process(research_run=research_run, log=log)
                research_run = None
                if candidate_path is not None:
                    state, active_run = _handle_candidate(
                        cfg=cfg,
                        runtime=runtime,
                        state=state,
                        active_run=active_run,
                        pending_candidates=pending_candidates,
                        candidate_path=candidate_path,
                        log=log,
                    )

            if active_run is None and state == PipelineState.IDLE and pending_candidates:
                candidate_path = pending_candidates.popleft()
                state, active_run = _start_stage1(
                    cfg=cfg,
                    runtime=runtime,
                    candidate_path=candidate_path,
                    log=log,
                )

            if active_run is not None and state == PipelineState.STAGE1_SHADOW_RUNNING:
                stage1_done = now >= active_run.deadline_ts
                if active_run.process is not None and active_run.process.poll() is not None:
                    stage1_done = True
                if active_run.baseline_process is not None and active_run.baseline_process.poll() is not None:
                    stage1_done = True
                if stage1_done:
                    state = _transition_state(log, state, PipelineState.STAGE1_EVAL, "stage1_finished")
                    _terminate_challenger_run(active_run)
                    stage1_end = int(min(now, active_run.deadline_ts))
                    stage1_res = evaluate_stage_gate(
                        stage="stage1_shadow",
                        champion_log=active_run.baseline_log_path or champion_log_path,
                        challenger_log=active_run.challenger_log_path,
                        window_start_ts=active_run.window_start_ts,
                        window_end_ts=stage1_end,
                        pnl_ratio_min=cfg.promote_pnl_ratio_min,
                        dd_tolerance_ratio=1.0 if cfg.require_dd_improvement else 9999.0,
                        fill_rate_floor_ratio=0.0,
                        enforce_safety=True,
                    )
                    active_run.stage1_result = stage_result_to_json(stage1_res)
                    write_json(active_run.run_dir / "stage1_report.json", active_run.stage1_result)
                    log.log("stage1_eval", active_run.stage1_result)

                    if not stage1_res.pass_bool:
                        state = _transition_state(log, state, PipelineState.REJECTED, stage1_res.reason)
                        _finalize_rejected(active_run, log=log, reason=stage1_res.reason)
                        active_run = None
                        state = _transition_state(log, state, PipelineState.IDLE, "pipeline_reset")
                    else:
                        state = _transition_state(log, state, PipelineState.STAGE1_5_LEGACY_SANITY, "stage1_passed")

            if active_run is not None and state == PipelineState.STAGE1_5_LEGACY_SANITY:
                if cfg.hyp_stage15_enabled:
                    stage15 = run_stage15_legacy_sanity(
                        cfg=cfg,
                        champion_log=champion_log_path,
                        candidate_path=active_run.candidate_path,
                    )
                    active_run.stage15_result = stage_result_to_json(stage15)
                    write_json(active_run.run_dir / "stage15_report.json", active_run.stage15_result)
                    log.log("stage15_sanity", active_run.stage15_result)
                    if not stage15.pass_bool:
                        state = _transition_state(log, state, PipelineState.REJECTED, stage15.reason)
                        _finalize_rejected(active_run, log=log, reason=stage15.reason)
                        active_run = None
                        state = _transition_state(log, state, PipelineState.IDLE, "pipeline_reset")
                        continue
                state, active_run = run_stage2_forward_legacy(
                    cfg=cfg,
                    runtime=runtime,
                    active_run=active_run,
                    log=log,
                )

            if active_run is not None and state == PipelineState.STAGE2_FORWARD_LEGACY_RUNNING:
                stage2_done = now >= active_run.deadline_ts
                if active_run.process is not None and active_run.process.poll() is not None:
                    stage2_done = True
                if stage2_done:
                    state = _transition_state(log, state, PipelineState.STAGE2_EVAL, "stage2_finished")
                    _terminate_process(active_run.process)
                    stage2_end = int(min(now, active_run.deadline_ts))
                    stage2 = evaluate_stage_gate(
                        stage="stage2_forward_legacy",
                        champion_log=champion_log_path,
                        challenger_log=active_run.challenger_log_path,
                        window_start_ts=active_run.window_start_ts,
                        window_end_ts=stage2_end,
                        pnl_ratio_min=cfg.hyp_stage2_pnl_noninferior_ratio,
                        dd_tolerance_ratio=cfg.hyp_stage2_dd_tolerance_ratio,
                        fill_rate_floor_ratio=cfg.hyp_stage2_fill_rate_floor_ratio,
                        enforce_safety=True,
                    )
                    active_run.stage2_result = stage_result_to_json(stage2)
                    write_json(active_run.run_dir / "stage2_forward_report.json", active_run.stage2_result)
                    log.log("stage2_eval", active_run.stage2_result)

                    if not stage2.pass_bool:
                        state = _transition_state(log, state, PipelineState.REJECTED, stage2.reason)
                        _finalize_rejected(active_run, log=log, reason=stage2.reason)
                        active_run = None
                        state = _transition_state(log, state, PipelineState.IDLE, "pipeline_reset")
                    else:
                        state = _transition_state(log, state, PipelineState.PROMOTION_READY, "stage2_passed")
                        packet = {
                            "candidate_path": str(active_run.candidate_path),
                            "stage1_result": active_run.stage1_result,
                            "stage15_result": active_run.stage15_result,
                            "stage2_result": active_run.stage2_result,
                            "ready_at": int(time.time()),
                        }
                        write_json(active_run.run_dir / "promotion_packet.json", packet)
                        log.log("promotion_decision_final", packet)

                        if _can_promote(args.mode, cfg, active_run):
                            _promote_challenger(
                                log=log,
                                champion=champion,
                                runtime=runtime,
                                candidate_path=active_run.candidate_path,
                            )
                            champion = _start_bot_process(
                                mode=runtime.get("champion_mode", "phase2"),
                                log_path=champion_log_path,
                                phase2_engine=str(runtime.get("champion_phase2_engine", "legacy")),
                                shadow_enabled=bool(runtime.get("champion_shadow_enabled", False)),
                                extra_env=runtime.get("champion_env", {}),
                            )
                            try_apply_taskpolicy_with_log(Path("logs/v24_hypervisor.jsonl"), champion.pid, role="champion")
                            promoted = True
                            state = _transition_state(log, state, PipelineState.PROMOTED, "autopromote_applied")
                        active_run = None
                        state = _transition_state(log, state, PipelineState.IDLE, "pipeline_reset")

            if args.once:
                break
            time.sleep(tick_sleep)
    finally:
        if research_run is not None:
            _terminate_process(research_run.process)
        if active_run is not None:
            _terminate_challenger_run(active_run)
        _terminate_process(champion)
        log.log("hypervisor", {"event": "shutdown", "promoted": promoted, "state": state.value})


def _start_stage1(
    *,
    cfg: BotConfig,
    runtime: dict[str, Any],
    candidate_path: Path,
    log: JsonlLogger,
) -> tuple[PipelineState, ChallengerRun]:
    run_dir = candidate_path.parent
    stage1_base_log = run_dir / "stage1_shadow_baseline.jsonl"
    stage1_challenger_log = run_dir / "stage1_shadow_challenger.jsonl"
    now = time.time()
    baseline = _start_bot_process(
        mode=runtime.get("champion_mode", "phase2"),
        log_path=stage1_base_log,
        phase2_engine="shadow_v23",
        shadow_enabled=True,
        extra_env=runtime.get("champion_env", {}),
    )
    challenger = _start_bot_process(
        mode=runtime.get("challenger_mode", "phase2"),
        log_path=stage1_challenger_log,
        phase2_engine="shadow_v23",
        shadow_enabled=True,
        extra_env={**runtime.get("challenger_env", {}), **_candidate_to_env(candidate_path)},
    )
    try_apply_taskpolicy_with_log(Path("logs/v24_hypervisor.jsonl"), baseline.pid, role="stage1_shadow_baseline")
    try_apply_taskpolicy_with_log(Path("logs/v24_hypervisor.jsonl"), challenger.pid, role="stage1_shadow_challenger")
    active = ChallengerRun(
        stage="stage1_shadow",
        candidate_path=candidate_path,
        run_dir=run_dir,
        challenger_log_path=stage1_challenger_log,
        process=challenger,
        baseline_log_path=stage1_base_log,
        baseline_process=baseline,
        window_start_ts=int(now),
        window_end_ts=int(now + cfg.challenge_eval_hours * 3600),
        deadline_ts=now + cfg.challenge_eval_hours * 3600,
    )
    log.log(
        "stage_transition",
        {
            "from": PipelineState.IDLE.value,
            "to": PipelineState.STAGE1_SHADOW_RUNNING.value,
            "reason": "stage1_started",
            "candidate_path": str(candidate_path),
            "baseline_pid": baseline.pid,
            "challenger_pid": challenger.pid,
        },
    )
    return PipelineState.STAGE1_SHADOW_RUNNING, active


def _handle_candidate(
    *,
    cfg: BotConfig,
    runtime: dict[str, Any],
    state: PipelineState,
    active_run: ChallengerRun | None,
    pending_candidates: deque[Path],
    candidate_path: Path,
    log: JsonlLogger,
) -> tuple[PipelineState, ChallengerRun | None]:
    if active_run is None and state == PipelineState.IDLE:
        return _start_stage1(cfg=cfg, runtime=runtime, candidate_path=candidate_path, log=log)

    pending_candidates.append(candidate_path)
    reason = "candidate_queued" if cfg.hyp_single_active_challenger else "candidate_queued_non_serial_mode"
    log.log(
        "stage_transition",
        {
            "from": state.value,
            "to": state.value,
            "reason": reason,
            "queue_len": len(pending_candidates),
            "candidate_path": str(candidate_path),
        },
    )
    return state, active_run


def _start_stage2(
    *,
    cfg: BotConfig,
    runtime: dict[str, Any],
    active_run: ChallengerRun,
    log: JsonlLogger,
) -> tuple[PipelineState, ChallengerRun]:
    return run_stage2_forward_legacy(
        cfg=cfg,
        runtime=runtime,
        active_run=active_run,
        log=log,
    )


def run_stage2_forward_legacy(
    *,
    cfg: BotConfig,
    runtime: dict[str, Any],
    active_run: ChallengerRun,
    log: JsonlLogger,
) -> tuple[PipelineState, ChallengerRun]:
    now = time.time()
    stage2_log = active_run.run_dir / "stage2_legacy_challenger.jsonl"
    stage2_proc = _start_bot_process(
        mode=runtime.get("challenger_mode", "phase2"),
        log_path=stage2_log,
        phase2_engine="legacy",
        shadow_enabled=False,
        extra_env={**runtime.get("challenger_env", {}), **_candidate_to_env(active_run.candidate_path)},
    )
    try_apply_taskpolicy_with_log(Path("logs/v24_hypervisor.jsonl"), stage2_proc.pid, role="stage2_legacy_challenger")
    active_run.stage = "stage2_forward_legacy"
    active_run.process = stage2_proc
    active_run.baseline_process = None
    active_run.baseline_log_path = None
    active_run.challenger_log_path = stage2_log
    active_run.window_start_ts = int(now)
    active_run.window_end_ts = int(now + cfg.hyp_stage2_forward_hours * 3600)
    active_run.deadline_ts = now + cfg.hyp_stage2_forward_hours * 3600
    log.log(
        "stage2_forward_start",
        {
            "candidate_path": str(active_run.candidate_path),
            "challenger_pid": stage2_proc.pid,
            "window_start": active_run.window_start_ts,
            "window_end": active_run.window_end_ts,
        },
    )
    return PipelineState.STAGE2_FORWARD_LEGACY_RUNNING, active_run


def run_stage15_legacy_sanity(
    *,
    cfg: BotConfig,
    champion_log: Path,
    candidate_path: Path,
) -> StageEvalResult:
    window_end = int(time.time())
    window_start = max(0, window_end - int(cfg.hyp_stage15_window_hours * 3600))
    champion_rows = _load_epoch_rows(champion_log, window_start, window_end)
    replay_ticks = [tick for row in champion_rows if (tick := parse_replay_tick(row)) is not None]
    params = _candidate_to_paramset(cfg=cfg, candidate_path=candidate_path)

    replay_metrics, outcomes = replay_with_params(replay_ticks, params)
    champion_metrics = load_metrics(champion_log, window_start_ts=window_start, window_end_ts=window_end)

    champion_pnl_proxy = _edge_proxy_from_rows(champion_rows, trade_size=params.trade_size)
    challenger_pnl_proxy = _edge_proxy_from_outcomes(outcomes, trade_size=params.trade_size)
    challenger_fill_rate = (replay_metrics.fill_count / replay_metrics.enter_count) if replay_metrics.enter_count > 0 else 0.0
    challenger_safe_mode_rate = (
        replay_metrics.safe_mode_count / replay_metrics.ticks if replay_metrics.ticks > 0 else 0.0
    )

    metrics_champion = EvalMetrics(
        realized_pnl=champion_pnl_proxy,
        roi_on_cost=champion_metrics.roi_on_cost,
        max_drawdown=champion_metrics.max_drawdown,
        settled_fills=champion_metrics.settled_fills,
        unit_error_count=champion_metrics.unit_error_count,
        double_open_incident=champion_metrics.double_open_incident,
        atomic_replace_violation=champion_metrics.atomic_replace_violation,
        fill_rate=champion_metrics.fill_rate,
        enter_rate=champion_metrics.enter_rate,
        safe_mode_rate=champion_metrics.safe_mode_rate,
        qexec_finite_rate=champion_metrics.qexec_finite_rate,
        ticks=champion_metrics.ticks,
    )
    metrics_challenger = EvalMetrics(
        realized_pnl=challenger_pnl_proxy,
        roi_on_cost=0.0,
        max_drawdown=0.0,
        settled_fills=replay_metrics.fill_count,
        unit_error_count=replay_metrics.unit_error_count,
        double_open_incident=replay_metrics.double_open_incident,
        atomic_replace_violation=replay_metrics.atomic_replace_violation,
        fill_rate=challenger_fill_rate,
        enter_rate=replay_metrics.enter_rate,
        safe_mode_rate=challenger_safe_mode_rate,
        qexec_finite_rate=replay_metrics.q_exec_finite_rate,
        ticks=replay_metrics.ticks,
    )

    if metrics_challenger.unit_error_count > 0:
        reason = "unit_error_fuse"
        passed = False
    elif metrics_challenger.double_open_incident > 0 or metrics_challenger.atomic_replace_violation > 0:
        reason = "state_safety_fuse"
        passed = False
    elif metrics_challenger.qexec_finite_rate < 0.99:
        reason = "qexec_finite_fuse"
        passed = False
    elif metrics_challenger.safe_mode_rate > 0.40 and metrics_challenger.enter_rate < 0.05:
        reason = "safe_mode_enter_rate_fuse"
        passed = False
    elif metrics_challenger.realized_pnl < (metrics_champion.realized_pnl * cfg.hyp_stage15_pnl_floor_ratio):
        reason = "pnl_floor_fuse"
        passed = False
    else:
        reason = "sanity_passed"
        passed = True

    return StageEvalResult(
        stage="stage1_5_legacy_sanity",
        pass_bool=passed,
        reason=reason,
        metrics_champion=metrics_champion,
        metrics_challenger=metrics_challenger,
        window_start=window_start,
        window_end=window_end,
    )


def _run_research(*, cfg: BotConfig, runtime: dict[str, Any]) -> list[str]:
    out_dir = Path(runtime.get("research_output_dir", "logs/v24_research"))
    cmd = [
        sys.executable,
        "-m",
        "src.research.wfo_optimizer",
        "--window-hours",
        str(cfg.wfo_window_hours),
        "--step-hours",
        str(cfg.wfo_interval_hours),
        "--out-dir",
        str(out_dir),
        "--data-lake-root",
        str(cfg.data_lake_root),
    ]
    return cmd


def _start_research_process(*, cfg: BotConfig, runtime: dict[str, Any]) -> ResearchRun:
    out_dir = Path(runtime.get("research_output_dir", "logs/v24_research"))
    cmd = _run_research(cfg=cfg, runtime=runtime)
    proc = subprocess.Popen(
        cmd,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try_apply_taskpolicy_with_log(Path("logs/v24_hypervisor.jsonl"), proc.pid, role="researcher")
    return ResearchRun(process=proc, started_at=time.time(), out_dir=out_dir)


def _finish_research_process(*, research_run: ResearchRun, log: JsonlLogger) -> Path | None:
    stdout, stderr = research_run.process.communicate(timeout=5)
    log.log(
        "hypervisor",
        {
            "event": "research_finished",
            "returncode": research_run.process.returncode,
            "stdout": (stdout or "")[-1000:],
            "stderr": (stderr or "")[-1000:],
        },
    )
    if research_run.process.returncode != 0:
        return None
    payload = _parse_json_tail(stdout or "")
    candidate_path = payload.get("candidate") if isinstance(payload, dict) else None
    if candidate_path and Path(candidate_path).exists():
        return Path(candidate_path)
    return _latest_candidate(research_run.out_dir)


def _start_bot_process(
    *,
    mode: str,
    log_path: Path,
    phase2_engine: str,
    shadow_enabled: bool,
    extra_env: dict[str, Any],
) -> subprocess.Popen[str]:
    env = os.environ.copy()
    env["BOT_MODE"] = str(mode)
    env["BOT_LOG_PATH"] = str(log_path)
    env["BOT_PHASE2_ENGINE"] = str(phase2_engine)
    env["BOT_SHADOW_MODE_ENABLED"] = "true" if shadow_enabled else "false"
    env["BOT_V24_ENABLED"] = "true"
    # Do not inherit parent Slack settings by default; runtime config must opt in explicitly.
    env["BOT_SLACK_ENABLED"] = "false"
    env["BOT_SLACK_WEBHOOK_URL"] = ""
    for key, value in extra_env.items():
        env[str(key)] = str(value)
    out_path = log_path.with_suffix(".out")
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out = out_path.open("a", encoding="utf-8")
    return subprocess.Popen([sys.executable, "-m", "src.main", "--mode", mode], env=env, stdout=out, stderr=out, text=True)


def _promote_challenger(*, log: JsonlLogger, champion: subprocess.Popen[str], runtime: dict[str, Any], candidate_path: Path) -> None:
    log.log("promotion_action", {"step": "close_only_requested"})
    _terminate_process(champion)
    live_config = Path(runtime.get("live_config_path", "configs/v24_live_config.json"))
    payload = json.loads(candidate_path.read_text(encoding="utf-8"))
    tmp = live_config.with_suffix(".tmp")
    live_config.parent.mkdir(parents=True, exist_ok=True)
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp.replace(live_config)
    log.log(
        "promotion_action",
        {
            "step": "config_swapped",
            "live_config": str(live_config),
            "candidate": str(candidate_path),
        },
    )


def _terminate_challenger_run(run: ChallengerRun) -> None:
    _terminate_process(run.process)
    _terminate_process(run.baseline_process)


def _terminate_process(proc: subprocess.Popen[str] | None) -> None:
    if proc is None or proc.poll() is not None:
        return
    proc.send_signal(signal.SIGTERM)
    try:
        proc.wait(timeout=10)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait(timeout=5)


def _load_runtime_config(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {}
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {}
    return raw if isinstance(raw, dict) else {}


def _parse_json_tail(text: str) -> dict[str, Any]:
    for line in reversed(text.splitlines()):
        line = line.strip()
        if not line:
            continue
        try:
            out = json.loads(line)
        except Exception:
            continue
        if isinstance(out, dict):
            return out
    return {}


def _latest_candidate(root: Path) -> Path | None:
    if not root.exists():
        return None
    candidates = sorted(root.glob("run_*/candidate_config.json"))
    return candidates[-1] if candidates else None


def _candidate_to_env(path: Path) -> dict[str, Any]:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {}
    params = payload.get("params") if isinstance(payload, dict) else None
    if not isinstance(params, dict):
        return {}
    out: dict[str, Any] = {}
    for key, value in params.items():
        out[str(key)] = value
    return out


def _candidate_to_paramset(*, cfg: BotConfig, candidate_path: Path) -> ParamSet:
    env_overrides = _candidate_to_env(candidate_path)

    def value(name: str, default: float) -> float:
        raw = env_overrides.get(name, default)
        try:
            return float(raw)
        except (TypeError, ValueError):
            return float(default)

    toxic_floor = value("BOT_TOXIC_FLOOR", cfg.toxic_floor)
    toxic_cap = max(value("BOT_TOXIC_CAP", cfg.toxic_cap), toxic_floor + 10.0)
    return ParamSet(
        delta_oracle=value("BOT_DELTA_ORACLE", cfg.delta_oracle),
        k_vol_buffer=value("BOT_K", cfg.k_vol_buffer),
        sigma_floor=value("BOT_SIGMA_FLOOR", cfg.sigma_floor),
        drawdown_threshold=value("BOT_DD_TH", cfg.drawdown_threshold),
        bounce_threshold=value("BOT_BB_TH", cfg.bounce_threshold),
        drift_suppress_factor=value("BOT_DRIFT_SUPPRESS_FACTOR", cfg.drift_suppress_factor),
        c_floor=value("BOT_C_FLOOR", cfg.c_floor),
        m0=value("BOT_M0", cfg.m0),
        est_maker_friction=value("BOT_EST_MAKER_FRICTION", cfg.est_maker_friction),
        est_taker_fee=value("BOT_EST_TAKER_FEE", cfg.est_taker_fee),
        trade_size=value("BOT_TRADE_SIZE", cfg.trade_size),
        toxic_floor=toxic_floor,
        toxic_cap=toxic_cap,
    )


def _load_epoch_rows(path: Path, window_start_ts: int, window_end_ts: int) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    if not path.exists():
        return rows
    with path.open("r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                row = json.loads(line)
            except json.JSONDecodeError:
                continue
            if not isinstance(row, dict) or row.get("event_type") != "epoch":
                continue
            ts = _row_ts(row)
            if ts < window_start_ts or ts >= window_end_ts:
                continue
            rows.append(row)
    rows.sort(key=_row_ts)
    return rows


def _row_ts(row: dict[str, Any]) -> int:
    ts = row.get("timestamps") or row.get("decision_ts") or row.get("ts") or 0
    if isinstance(ts, (int, float)):
        ts_i = int(ts)
        if ts_i > 10_000_000_000:
            ts_i //= 1000
        return max(0, ts_i)
    return 0


def _edge_proxy_from_rows(rows: list[dict[str, Any]], *, trade_size: float) -> float:
    total = 0.0
    size = max(0.0, float(trade_size))
    for row in rows:
        decision = str(row.get("decision") or "")
        if decision not in {"ENTER_UP", "ENTER_DOWN"}:
            continue
        p_win = _as_float(row.get("p_win"), default=0.5)
        q_exec = _as_float(row.get("Q_exec_size"), default=float("nan"))
        c_final = _as_float(row.get("c_final"), default=0.0)
        m0 = _as_float(row.get("m0"), default=0.0)
        if not _is_finite_prob(q_exec):
            continue
        ev_net = p_win - q_exec - c_final - m0
        total += ev_net * size
    return total


def _edge_proxy_from_outcomes(outcomes: list[DecisionOutcome], *, trade_size: float) -> float:
    total = 0.0
    size = max(0.0, float(trade_size))
    for outcome in outcomes:
        if outcome.action not in {"ENTER_UP", "ENTER_DOWN"}:
            continue
        if outcome.costs is None or not _is_finite_prob(outcome.q_exec):
            continue
        ev_net = outcome.p_win_directional - outcome.q_exec - outcome.costs.c_final - outcome.costs.m0
        total += ev_net * size
    return total


def _as_float(value: Any, *, default: float) -> float:
    try:
        out = float(value)
    except (TypeError, ValueError):
        return float(default)
    return out


def _is_finite_prob(value: float) -> bool:
    return value == value and value != float("inf") and value != float("-inf")


def _transition_state(log: JsonlLogger, state_from: PipelineState, state_to: PipelineState, reason: str) -> PipelineState:
    log.log(
        "stage_transition",
        {
            "from": state_from.value,
            "to": state_to.value,
            "reason": reason,
        },
    )
    return state_to


def _finalize_rejected(active_run: ChallengerRun, *, log: JsonlLogger, reason: str) -> None:
    packet = {
        "candidate_path": str(active_run.candidate_path),
        "stage1_result": active_run.stage1_result,
        "stage15_result": active_run.stage15_result,
        "stage2_result": active_run.stage2_result,
        "rejected_reason": reason,
        "rejected_at": int(time.time()),
    }
    write_json(active_run.run_dir / "promotion_packet.json", packet)
    log.log("promotion_decision_final", packet)


def write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def _should_autopromote(mode: str, cfg: BotConfig) -> bool:
    return mode == "autopromote" and bool(cfg.v24_autopromote_enabled)


def _stage_passed(payload: dict[str, Any] | None) -> bool:
    return bool(payload and payload.get("pass_bool") is True)


def _can_promote(mode: str, cfg: BotConfig, run: ChallengerRun) -> bool:
    if not _should_autopromote(mode, cfg):
        return False
    if not _stage_passed(run.stage1_result):
        return False
    if cfg.hyp_stage15_enabled and not _stage_passed(run.stage15_result):
        return False
    if not _stage_passed(run.stage2_result):
        return False
    return True


if __name__ == "__main__":
    main()
