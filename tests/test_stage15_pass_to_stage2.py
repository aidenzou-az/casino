from __future__ import annotations

import json
from pathlib import Path

from src.config import BotConfig
from src.logger import JsonlLogger
from src.v24.evaluator import evaluate_stage15_sanity
from src.v24.hypervisor import ChallengerRun, PipelineState, _start_stage2


class _FakeProc:
    def __init__(self, pid: int) -> None:
        self.pid = pid
        self._alive = True

    def poll(self):  # noqa: ANN001
        return None if self._alive else 0

    def send_signal(self, _sig):  # noqa: ANN001
        self._alive = False

    def wait(self, timeout=None):  # noqa: ANN001,ARG002
        self._alive = False
        return 0

    def kill(self):
        self._alive = False


def _write(path: Path, rows: list[dict]) -> None:
    with path.open("w", encoding="utf-8") as f:
        for row in rows:
            f.write(json.dumps(row) + "\n")


def test_stage15_pass_then_start_stage2(tmp_path: Path, monkeypatch) -> None:
    champion_log = tmp_path / "champion.jsonl"
    challenger_log = tmp_path / "challenger.jsonl"
    row = {
        "event_type": "epoch",
        "timestamps": 1000,
        "epoch_end": 1100,
        "strike": 100.0,
        "P_now": 120.0,
        "decision": "ENTER_UP",
        "execution_state": "IDLE",
        "Q_exec_size": 0.6,
        "execution_actions": [
            {"action": "place", "order_id": "o1", "direction": "UP", "token_id": "u"},
            {"action": "fill", "order_id": "o1", "price": 0.6, "size": 1.0},
        ],
    }
    _write(champion_log, [row])
    _write(challenger_log, [row])
    sanity = evaluate_stage15_sanity(
        champion_log=champion_log,
        challenger_log=challenger_log,
        window_start_ts=900,
        window_end_ts=1200,
        pnl_floor_ratio=0.70,
    )
    assert sanity.pass_bool is True

    counter = {"pid": 100}

    def _fake_start_bot_process(**_kwargs):  # noqa: ANN003
        counter["pid"] += 1
        return _FakeProc(counter["pid"])

    monkeypatch.setattr("src.v24.hypervisor._start_bot_process", _fake_start_bot_process)
    monkeypatch.setattr("src.v24.hypervisor.try_apply_taskpolicy_with_log", lambda *args, **kwargs: None)

    candidate_path = tmp_path / "candidate_config.json"
    candidate_path.write_text(json.dumps({"params": {}}), encoding="utf-8")
    active = ChallengerRun(
        stage="stage1_shadow",
        candidate_path=candidate_path,
        run_dir=tmp_path,
        challenger_log_path=challenger_log,
        process=None,
        baseline_log_path=champion_log,
        baseline_process=None,
        window_start_ts=0,
        window_end_ts=0,
        deadline_ts=0,
        stage1_result={"pass_bool": True},
        stage15_result={"pass_bool": True},
    )
    cfg = BotConfig()
    state, new_active = _start_stage2(
        cfg=cfg,
        runtime={"challenger_mode": "phase2", "challenger_env": {}},
        active_run=active,
        log=JsonlLogger(tmp_path / "h.jsonl"),
    )
    assert state == PipelineState.STAGE2_FORWARD_LEGACY_RUNNING
    assert new_active.stage == "stage2_forward_legacy"
    assert new_active.process is not None
    assert new_active.window_end_ts > new_active.window_start_ts

