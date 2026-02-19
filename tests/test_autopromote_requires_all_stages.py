from __future__ import annotations

from pathlib import Path

from src.config import BotConfig
from src.v24.hypervisor import ChallengerRun, _can_promote


def test_autopromote_requires_all_stages() -> None:
    cfg = BotConfig(v24_autopromote_enabled=True, hyp_stage15_enabled=True)
    run = ChallengerRun(
        stage="stage2_forward_legacy",
        candidate_path=Path("c.json"),
        run_dir=Path("."),
        challenger_log_path=Path("c.log"),
        process=None,
        baseline_log_path=None,
        baseline_process=None,
        window_start_ts=0,
        window_end_ts=0,
        deadline_ts=0,
        stage1_result={"pass_bool": True},
        stage15_result={"pass_bool": True},
        stage2_result={"pass_bool": False},
    )
    assert _can_promote("autopromote", cfg, run) is False

    run_ok = ChallengerRun(
        stage="stage2_forward_legacy",
        candidate_path=Path("c.json"),
        run_dir=Path("."),
        challenger_log_path=Path("c.log"),
        process=None,
        baseline_log_path=None,
        baseline_process=None,
        window_start_ts=0,
        window_end_ts=0,
        deadline_ts=0,
        stage1_result={"pass_bool": True},
        stage15_result={"pass_bool": True},
        stage2_result={"pass_bool": True},
    )
    assert _can_promote("autopromote", cfg, run_ok) is True

