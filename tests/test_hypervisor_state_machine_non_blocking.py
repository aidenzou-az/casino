from __future__ import annotations

import json
import time
from pathlib import Path

from src.config import BotConfig
from src.logger import JsonlLogger
from src.v24.hypervisor import ChallengerRun, PipelineState, _start_stage2


class _FakeProc:
    def __init__(self, pid: int) -> None:
        self.pid = pid
        self.alive = True

    def poll(self):  # noqa: ANN001
        return None if self.alive else 0

    def send_signal(self, _sig):  # noqa: ANN001
        self.alive = False

    def wait(self, timeout=None):  # noqa: ANN001,ARG002
        self.alive = False
        return 0

    def kill(self):
        self.alive = False


def test_hypervisor_state_machine_non_blocking(tmp_path: Path, monkeypatch) -> None:
    candidate = tmp_path / "candidate_config.json"
    candidate.write_text(json.dumps({"params": {}}), encoding="utf-8")

    active = ChallengerRun(
        stage="stage1_shadow",
        candidate_path=candidate,
        run_dir=tmp_path,
        challenger_log_path=tmp_path / "stage1.log",
        process=None,
        baseline_log_path=tmp_path / "baseline.log",
        baseline_process=None,
        window_start_ts=0,
        window_end_ts=0,
        deadline_ts=0,
        stage1_result={"pass_bool": True},
        stage15_result={"pass_bool": True},
    )

    pids = {"value": 100}

    def _fake_start_bot_process(**_kwargs):  # noqa: ANN003
        pids["value"] += 1
        return _FakeProc(pids["value"])

    monkeypatch.setattr("src.v24.hypervisor._start_bot_process", _fake_start_bot_process)
    monkeypatch.setattr("src.v24.hypervisor.try_apply_taskpolicy_with_log", lambda *args, **kwargs: None)

    started = time.perf_counter()
    state, out = _start_stage2(
        cfg=BotConfig(hyp_stage2_forward_hours=4),
        runtime={"challenger_mode": "phase2", "challenger_env": {}},
        active_run=active,
        log=JsonlLogger(tmp_path / "h.jsonl"),
    )
    elapsed = time.perf_counter() - started

    assert state == PipelineState.STAGE2_FORWARD_LEGACY_RUNNING
    assert out.process is not None
    assert out.deadline_ts > time.time()
    assert elapsed < 0.1

