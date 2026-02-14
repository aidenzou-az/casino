import json
from pathlib import Path

from src.logger import JsonlLogger


def test_logger_sanitizes_non_finite_values(tmp_path: Path) -> None:
    log_path = tmp_path / "bot.jsonl"
    logger = JsonlLogger(log_path)
    logger.log("epoch", {"value": float("inf"), "inner": {"n": float("nan")}})

    line = log_path.read_text().strip()
    payload = json.loads(line)
    assert payload["value"] is None
    assert payload["inner"]["n"] is None
