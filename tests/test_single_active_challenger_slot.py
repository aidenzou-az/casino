from __future__ import annotations

from collections import deque
from pathlib import Path

from src.config import BotConfig
from src.logger import JsonlLogger
from src.v24.hypervisor import ChallengerRun, PipelineState, _handle_candidate


def test_single_active_challenger_slot_queues_new_candidate(tmp_path: Path, monkeypatch) -> None:
    cfg = BotConfig()
    runtime: dict[str, object] = {}
    pending: deque[Path] = deque()
    candidate_path = tmp_path / "candidate.json"
    candidate_path.write_text("{}", encoding="utf-8")

    active = ChallengerRun(
        stage="stage1_shadow",
        candidate_path=tmp_path / "current.json",
        run_dir=tmp_path,
        challenger_log_path=tmp_path / "current.log",
        process=None,
        baseline_log_path=None,
        baseline_process=None,
        window_start_ts=0,
        window_end_ts=0,
        deadline_ts=0,
    )

    called = {"start": 0}

    def _fake_start_stage1(**_kwargs):  # noqa: ANN003
        called["start"] += 1
        return PipelineState.STAGE1_SHADOW_RUNNING, active

    monkeypatch.setattr("src.v24.hypervisor._start_stage1", _fake_start_stage1)

    new_state, new_active = _handle_candidate(
        cfg=cfg,
        runtime=runtime,
        state=PipelineState.STAGE1_SHADOW_RUNNING,
        active_run=active,
        pending_candidates=pending,
        candidate_path=candidate_path,
        log=JsonlLogger(tmp_path / "h.jsonl"),
    )
    assert called["start"] == 0
    assert new_state == PipelineState.STAGE1_SHADOW_RUNNING
    assert new_active is active
    assert len(pending) == 1
    assert pending[0] == candidate_path

