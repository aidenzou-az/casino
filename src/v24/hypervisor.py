from __future__ import annotations

import argparse
import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

from ..config import BotConfig
from ..logger import JsonlLogger
from .evaluator import compare_champion_challenger, decision_to_json
from .runtime_qos import try_apply_taskpolicy_with_log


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

    champion = _start_bot_process(
        mode=runtime.get("champion_mode", "phase2"),
        log_path=Path(runtime.get("champion_log_path", "logs/v24_champion.jsonl")),
        phase2_engine=str(runtime.get("champion_phase2_engine", "legacy")),
        shadow_enabled=bool(runtime.get("champion_shadow_enabled", False)),
        extra_env=runtime.get("champion_env", {}),
    )
    try_apply_taskpolicy_with_log(Path("logs/v24_hypervisor.jsonl"), champion.pid, role="champion")
    log.log("hypervisor", {"event": "champion_started", "pid": champion.pid, "mode": args.mode})

    next_wfo = time.time()
    challenger: subprocess.Popen[str] | None = None
    challenger_started_at = 0.0
    challenger_log_path = Path(runtime.get("challenger_log_path", "logs/v24_challenger.jsonl"))
    promoted = False

    try:
        while True:
            now = time.time()
            if now >= next_wfo:
                candidate_path = _run_research(cfg=cfg, runtime=runtime, log=log)
                next_wfo = now + max(3600.0, cfg.wfo_interval_hours * 3600.0)
                if candidate_path and challenger is None:
                    challenger = _start_bot_process(
                        mode=runtime.get("challenger_mode", "phase2"),
                        log_path=challenger_log_path,
                        phase2_engine="shadow_v23",
                        shadow_enabled=True,
                        extra_env={**runtime.get("challenger_env", {}), **_candidate_to_env(candidate_path)},
                    )
                    challenger_started_at = now
                    try_apply_taskpolicy_with_log(Path("logs/v24_hypervisor.jsonl"), challenger.pid, role="challenger")
                    log.log(
                        "hypervisor",
                        {
                            "event": "challenger_started",
                            "pid": challenger.pid,
                            "candidate_path": str(candidate_path),
                        },
                    )

            if challenger is not None:
                elapsed_h = (now - challenger_started_at) / 3600.0
                if elapsed_h >= cfg.challenge_eval_hours or challenger.poll() is not None:
                    _terminate_process(challenger)
                    champion_log_path = Path(runtime.get("champion_log_path", "logs/v24_champion.jsonl"))
                    decision = compare_champion_challenger(
                        champion_log=champion_log_path,
                        challenger_log=challenger_log_path,
                        pnl_ratio_min=cfg.promote_pnl_ratio_min,
                        require_dd_improvement=cfg.require_dd_improvement,
                    )
                    log.log("promotion_decision", decision_to_json(decision))
                    if args.mode == "autopromote" and cfg.v24_autopromote_enabled and decision.should_promote:
                        _promote_challenger(
                            log=log,
                            champion=champion,
                            runtime=runtime,
                        )
                        champion = _start_bot_process(
                            mode=runtime.get("champion_mode", "phase2"),
                            log_path=Path(runtime.get("champion_log_path", "logs/v24_champion.jsonl")),
                            phase2_engine=str(runtime.get("champion_phase2_engine", "legacy")),
                            shadow_enabled=bool(runtime.get("champion_shadow_enabled", False)),
                            extra_env=runtime.get("champion_env", {}),
                        )
                        promoted = True
                    challenger = None

            if args.once:
                break
            time.sleep(2.0)
    finally:
        if challenger is not None:
            _terminate_process(challenger)
        _terminate_process(champion)
        log.log("hypervisor", {"event": "shutdown", "promoted": promoted})


def _run_research(*, cfg: BotConfig, runtime: dict[str, Any], log: JsonlLogger) -> Path | None:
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
    env = os.environ.copy()
    proc = subprocess.run(cmd, capture_output=True, text=True, env=env, check=False)
    log.log(
        "hypervisor",
        {
            "event": "research_finished",
            "returncode": proc.returncode,
            "stdout": proc.stdout[-1000:],
            "stderr": proc.stderr[-1000:],
        },
    )
    if proc.returncode != 0:
        return None
    payload = _parse_json_tail(proc.stdout)
    candidate_path = payload.get("candidate") if isinstance(payload, dict) else None
    if candidate_path and Path(candidate_path).exists():
        return Path(candidate_path)
    return _latest_candidate(out_dir)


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
    env["BOT_SLACK_ENABLED"] = env.get("BOT_SLACK_ENABLED", "false")
    for k, v in extra_env.items():
        env[str(k)] = str(v)
    out_path = log_path.with_suffix(".out")
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out = out_path.open("a", encoding="utf-8")
    return subprocess.Popen([sys.executable, "-m", "src.main", "--mode", mode], env=env, stdout=out, stderr=out, text=True)


def _promote_challenger(*, log: JsonlLogger, champion: subprocess.Popen[str], runtime: dict[str, Any]) -> None:
    # CloseOnly intent: request safe shutdown before replacing config.
    log.log("promotion_action", {"step": "close_only_requested"})
    _terminate_process(champion)

    live_config = Path(runtime.get("live_config_path", "configs/v24_live_config.json"))
    candidate = _latest_candidate(Path(runtime.get("research_output_dir", "logs/v24_research")))
    if candidate is None:
        log.log("promotion_action", {"step": "skipped", "reason": "candidate_missing"})
        return
    payload = json.loads(candidate.read_text(encoding="utf-8"))
    tmp = live_config.with_suffix(".tmp")
    live_config.parent.mkdir(parents=True, exist_ok=True)
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp.replace(live_config)
    log.log("promotion_action", {"step": "config_swapped", "live_config": str(live_config), "candidate": str(candidate)})


def _terminate_process(proc: subprocess.Popen[str]) -> None:
    if proc.poll() is not None:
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


if __name__ == "__main__":
    main()

