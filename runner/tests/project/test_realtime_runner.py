"""The committed runner protocol module matches contracts/realtime."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

from src.generated import realtime_runner

REPO = Path(__file__).resolve().parents[3]
GENERATOR = REPO / "scripts" / "contracts" / "realtime.py"


def test_module_matches_the_schema() -> None:
    result = subprocess.run(  # noqa: S603 -- fixed argv, no shell
        [
            sys.executable,
            str(GENERATOR),
            "--check",
            "--output",
            "runner/src/generated/realtime_runner.py",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr


def test_constants_are_the_shared_wire_limits() -> None:
    assert realtime_runner.FILE_CHUNK_B64_SIZE % 4 == 0
    assert realtime_runner.SOCKETIO_MAX_FRAME_BYTES == 16 * 1024 * 1024
