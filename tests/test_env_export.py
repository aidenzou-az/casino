from __future__ import annotations

from pathlib import Path

from src.calibration.report import write_env_file
from src.calibration.types import ParamSet
from src.config import BotConfig


def test_exported_env_can_be_loaded_by_bot_config(monkeypatch, tmp_path: Path) -> None:
    params = ParamSet(
        delta_oracle=12.5,
        k_vol_buffer=1.2,
        sigma_floor=0.00033,
        drawdown_threshold=88.0,
        bounce_threshold=77.0,
        drift_suppress_factor=0.2,
        c_floor=0.03,
        m0=0.015,
        est_maker_friction=0.004,
        est_taker_fee=0.001,
        trade_size=7.0,
        toxic_floor=25.0,
        toxic_cap=90.0,
    )

    env_path = tmp_path / "recommended.env"
    write_env_file(env_path, params, header="test")

    for line in env_path.read_text().splitlines():
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        monkeypatch.setenv(key, value)

    cfg = BotConfig.from_env()
    assert cfg.delta_oracle == params.delta_oracle
    assert cfg.k_vol_buffer == params.k_vol_buffer
    assert cfg.sigma_floor == params.sigma_floor
    assert cfg.drawdown_threshold == params.drawdown_threshold
    assert cfg.bounce_threshold == params.bounce_threshold
    assert cfg.drift_suppress_factor == params.drift_suppress_factor
    assert cfg.c_floor == params.c_floor
    assert cfg.m0 == params.m0
    assert cfg.est_maker_friction == params.est_maker_friction
    assert cfg.est_taker_fee == params.est_taker_fee
    assert cfg.trade_size == params.trade_size
    assert cfg.toxic_floor == params.toxic_floor
    assert cfg.toxic_cap == params.toxic_cap
