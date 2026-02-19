from __future__ import annotations

import os
import subprocess
from pathlib import Path

from ..logger import JsonlLogger


def lower_process_priority(nice_delta: int = 10) -> tuple[bool, str]:
    try:
        os.nice(max(0, int(nice_delta)))
        return True, "ok"
    except Exception as exc:  # noqa: BLE001
        return False, f"nice_error:{exc}"


def apply_taskpolicy_background(pid: int) -> tuple[bool, str]:
    if pid <= 0:
        return False, "invalid_pid"
    try:
        proc = subprocess.run(
            ["taskpolicy", "-b", "-p", str(pid)],
            capture_output=True,
            text=True,
            check=False,
        )
    except Exception as exc:  # noqa: BLE001
        return False, f"taskpolicy_error:{exc}"

    if proc.returncode == 0:
        return True, "ok"
    stderr = (proc.stderr or "").strip()
    stdout = (proc.stdout or "").strip()
    msg = stderr or stdout or f"taskpolicy_rc_{proc.returncode}"
    return False, msg


def try_apply_taskpolicy_with_log(logger_path: Path, pid: int, role: str) -> None:
    ok, reason = apply_taskpolicy_background(pid)
    logger = JsonlLogger(logger_path)
    logger.log(
        "process_qos",
        {
            "pid": pid,
            "role": role,
            "taskpolicy_applied": ok,
            "taskpolicy_reason": reason,
        },
    )

