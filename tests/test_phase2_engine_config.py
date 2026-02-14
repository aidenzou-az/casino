from __future__ import annotations

import pytest

from src.config import BotConfig


def test_phase2_engine_shadow_defaults_shadow_flag_true_when_env_missing(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("BOT_PHASE2_ENGINE", "shadow_v23")
    monkeypatch.delenv("BOT_SHADOW_MODE_ENABLED", raising=False)

    cfg = BotConfig.from_env()
    assert cfg.phase2_engine == "shadow_v23"
    assert cfg.shadow_mode_enabled is True


def test_phase2_engine_and_shadow_flag_must_be_consistent(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("BOT_PHASE2_ENGINE", "legacy")
    monkeypatch.setenv("BOT_SHADOW_MODE_ENABLED", "true")

    with pytest.raises(ValueError, match="inconsistent"):
        BotConfig.from_env()


def test_shadow_flag_only_can_enable_shadow_engine(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("BOT_PHASE2_ENGINE", raising=False)
    monkeypatch.setenv("BOT_SHADOW_MODE_ENABLED", "true")

    cfg = BotConfig.from_env()
    assert cfg.phase2_engine == "shadow_v23"
    assert cfg.shadow_mode_enabled is True


def test_phase2_engine_rejects_unknown_value(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("BOT_PHASE2_ENGINE", "foo")
    monkeypatch.delenv("BOT_SHADOW_MODE_ENABLED", raising=False)

    with pytest.raises(ValueError, match="BOT_PHASE2_ENGINE"):
        BotConfig.from_env()
