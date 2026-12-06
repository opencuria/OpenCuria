"""The committed runner protocol module matches contracts/realtime."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

from common.generated import realtime_runner

REPO = Path(__file__).resolve().parents[3]
GENERATOR = REPO / "scripts" / "contracts" / "realtime.py"


def check_generated(path: str) -> subprocess.CompletedProcess[str]:
    """Regenerate *path* in memory and compare it with the committed file."""
    return subprocess.run(  # noqa: S603 -- fixed argv, no shell
        [sys.executable, str(GENERATOR), "--check", "--output", path],
        capture_output=True,
        text=True,
        check=False,
    )


def test_module_matches_the_schema() -> None:
    result = check_generated("backend/common/generated/realtime_runner.py")
    assert result.returncode == 0, result.stderr


def test_every_event_is_in_exactly_one_direction() -> None:
    directions = (
        realtime_runner.RUNNER_TO_BACKEND,
        realtime_runner.RUNNER_TO_BACKEND_CALLS,
        realtime_runner.BACKEND_TO_RUNNER,
        realtime_runner.BACKEND_TO_RUNNER_CALLS,
    )
    names = [str(event) for events in directions for event in events]
    assert len(names) == len(set(names))
    assert realtime_runner.RUNNER_HEARTBEAT == "runner:heartbeat"
    assert realtime_runner.RUNNER_HEARTBEAT.payload is realtime_runner.RunnerHeartbeat
