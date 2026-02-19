from __future__ import annotations

from pathlib import Path

from src.v24.hypervisor import _start_bot_process


class _DummyProc:
    def __init__(self, pid: int = 12345) -> None:
        self.pid = pid

    def poll(self):  # noqa: ANN001
        return None


def test_start_bot_process_does_not_inherit_parent_slack_env(tmp_path: Path, monkeypatch) -> None:
    captured: dict[str, dict[str, str]] = {}

    def _fake_popen(*args, **kwargs):  # noqa: ANN002,ANN003
        captured["env"] = dict(kwargs.get("env") or {})
        return _DummyProc()

    monkeypatch.setenv("BOT_SLACK_ENABLED", "true")
    monkeypatch.setenv("BOT_SLACK_WEBHOOK_URL", "https://hooks.slack.com/services/LEAK/SHOULD/NOT")
    monkeypatch.setattr("src.v24.hypervisor.subprocess.Popen", _fake_popen)

    _start_bot_process(
        mode="phase2",
        log_path=tmp_path / "bot.jsonl",
        phase2_engine="legacy",
        shadow_enabled=False,
        extra_env={},
    )
    env = captured["env"]
    assert env["BOT_SLACK_ENABLED"] == "false"
    assert env["BOT_SLACK_WEBHOOK_URL"] == ""


def test_start_bot_process_allows_explicit_slack_override(tmp_path: Path, monkeypatch) -> None:
    captured: dict[str, dict[str, str]] = {}

    def _fake_popen(*args, **kwargs):  # noqa: ANN002,ANN003
        captured["env"] = dict(kwargs.get("env") or {})
        return _DummyProc()

    monkeypatch.setenv("BOT_SLACK_ENABLED", "false")
    monkeypatch.setenv("BOT_SLACK_WEBHOOK_URL", "")
    monkeypatch.setattr("src.v24.hypervisor.subprocess.Popen", _fake_popen)

    _start_bot_process(
        mode="phase2",
        log_path=tmp_path / "bot.jsonl",
        phase2_engine="legacy",
        shadow_enabled=False,
        extra_env={
            "BOT_SLACK_ENABLED": "true",
            "BOT_SLACK_WEBHOOK_URL": "https://hooks.slack.com/services/EXPLICIT/ONLY/HERE",
        },
    )
    env = captured["env"]
    assert env["BOT_SLACK_ENABLED"] == "true"
    assert env["BOT_SLACK_WEBHOOK_URL"] == "https://hooks.slack.com/services/EXPLICIT/ONLY/HERE"

