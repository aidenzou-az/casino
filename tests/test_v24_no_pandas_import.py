from __future__ import annotations

from pathlib import Path


def test_research_path_has_no_pandas_imports() -> None:
    root = Path(__file__).resolve().parents[1] / "src" / "research"
    found: list[Path] = []
    for path in root.glob("*.py"):
        text = path.read_text(encoding="utf-8")
        if "import pandas" in text or "pandas as" in text:
            found.append(path)
    assert found == []

