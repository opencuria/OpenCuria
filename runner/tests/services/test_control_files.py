"""The files that the installer reads and touches while the runner runs."""

from __future__ import annotations

import json
import os
import time
from datetime import datetime, timezone
from pathlib import Path

import pytest

from src.services.control_files import DRAIN_LIFETIME, ControlFiles, RunnerStatus

_STATUS = RunnerStatus(
    version="1.44", pid=42, connected=True, builds=2, ready_to_stop=False
)


def _touch_drain(state_dir: Path, *, age: float) -> None:
    drain = state_dir / "control" / "drain"
    drain.parent.mkdir(exist_ok=True)
    drain.touch()
    os.utime(drain, (time.time() - age, time.time() - age))


def test_the_status_says_what_the_installer_asks_for(tmp_path: Path) -> None:
    files = ControlFiles(tmp_path)
    files.write_status(_STATUS)
    path = tmp_path / "control" / "status.json"
    document = json.loads(path.read_text())
    at = datetime.strptime(document.pop("at"), "%Y-%m-%dT%H:%M:%S%z")
    age = datetime.now(timezone.utc) - at
    assert -2 < age.total_seconds() < 60
    assert document == {
        "schema": 1,
        "version": "1.44",
        "pid": 42,
        "connected": True,
        "builds": 2,
        "ready_to_stop": False,
    }
    assert path.stat().st_mode & 0o777 == 0o600
    assert path.parent.stat().st_mode & 0o777 == 0o700


def test_a_status_replaces_the_one_before_it_whole(tmp_path: Path) -> None:
    files = ControlFiles(str(tmp_path))
    files.write_status(_STATUS)
    path = tmp_path / "control" / "status.json"
    with path.open() as reader:
        # A longer rest of a process that was killed while it wrote.
        (tmp_path / "control" / "status.json.new").write_text("x" * 5000)
        files.write_status(
            RunnerStatus("1.44", 43, False, 0, True, error="Invalid API token")
        )
        assert json.loads(reader.read())["pid"] == 42
    document = json.loads(path.read_text())
    assert (document["pid"], document["error"]) == (43, "Invalid API token")
    assert [entry.name for entry in path.parent.iterdir()] == ["status.json"]


@pytest.mark.parametrize(
    ("age", "draining"),
    [
        (0, True),
        (DRAIN_LIFETIME - 60, True),
        # The installer died, or the clock was set back since.
        (DRAIN_LIFETIME + 60, False),
        (6 * 3600, False),
        (-DRAIN_LIFETIME - 60, False),
    ],
)
def test_only_a_fresh_drain_file_counts(
    tmp_path: Path, age: float, draining: bool
) -> None:
    files = ControlFiles(tmp_path)
    assert not files.is_draining()
    _touch_drain(tmp_path, age=age)
    assert files.is_draining() is draining
    (tmp_path / "control" / "drain").unlink()
    assert not files.is_draining()
