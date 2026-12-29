"""The installer sees how the runner is, and the runner does what it asks."""

from __future__ import annotations

import asyncio
import json
import os
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
import structlog.testing

from src.operations.control import Reachability, RunnerControl
from src.services.control_files import DRAIN_LIFETIME, ControlFiles
from tests.support.operations import BUILD, STOP, OperationProcess
from tests.support.waiting import eventually


@dataclass
class _Rig:
    """An installer's view of a runner process."""

    state: Path
    process: OperationProcess
    control: RunnerControl

    @property
    def status_file(self) -> Path:
        return self.state / "control" / "status.json"

    @property
    def drain_file(self) -> Path:
        return self.state / "control" / "drain"

    def ask_to_drain(self, *, age: float = 0) -> None:
        self.drain_file.parent.mkdir(exist_ok=True)
        self.drain_file.touch()
        os.utime(self.drain_file, (time.time() - age, time.time() - age))

    async def status(self) -> dict[str, Any]:
        await self.control.step()
        return json.loads(self.status_file.read_text())


@pytest.fixture
def rig(tmp_path: Path) -> _Rig:
    process = OperationProcess(tmp_path)
    control = RunnerControl(
        ControlFiles(tmp_path),
        process.executor,
        version="1.44",
        reachability=lambda: Reachability(connected=True),
    )
    return _Rig(tmp_path, process, control)


async def test_the_installer_waits_for_a_build_and_no_new_one_starts(
    rig: _Rig,
) -> None:
    await rig.process.deliver(BUILD, "running")
    status = await rig.status()
    assert (status["version"], status["pid"]) == ("1.44", os.getpid())
    assert (status["connected"], status["builds"]) == (True, 1)
    assert status["ready_to_stop"] is False

    rig.ask_to_drain()
    assert (await rig.status())["ready_to_stop"] is False
    await rig.process.deliver(BUILD, "waiting")
    rig.process.let_end("running", "waiting")
    await eventually(lambda: rig.process.executor.images_running == 0)
    status = await rig.status()
    assert (status["builds"], status["ready_to_stop"]) == (0, True)
    assert rig.process.started == ["running"]

    # The update was given up: this process goes on.
    rig.drain_file.unlink()
    assert (await rig.status())["ready_to_stop"] is False
    await eventually(lambda: rig.process.started == ["running", "waiting"])


async def test_a_moment_without_any_operation_is_waited_for_but_not_forever(
    rig: _Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    await rig.process.deliver(STOP, "stop")
    rig.ask_to_drain()
    status = await rig.status()
    assert (status["builds"], status["ready_to_stop"]) == (0, False)

    monkeypatch.setattr("src.operations.control._PATIENCE", 0.0)
    await asyncio.sleep(0.01)
    # A stop gives it some time and the next process settles it otherwise.
    assert (await rig.status())["ready_to_stop"] is True
    rig.process.let_end("stop")


@pytest.mark.parametrize("age", [DRAIN_LIFETIME + 1, 6 * 3600.0])
async def test_a_drain_file_that_nobody_touches_any_more_ends_by_itself(
    rig: _Rig, age: float
) -> None:
    await rig.status()
    rig.ask_to_drain()
    assert (await rig.status())["ready_to_stop"] is True
    await rig.process.deliver(BUILD, "build")
    assert rig.process.started == []

    # The installer was killed: its last touch gets old.
    rig.ask_to_drain(age=age)
    assert (await rig.status())["ready_to_stop"] is False
    await eventually(lambda: rig.process.started == ["build"])
    rig.process.let_end("build")


async def test_a_change_is_told_at_once_and_the_same_again_from_time_to_time(
    rig: _Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    await rig.status()
    first = rig.status_file.stat().st_ino
    await rig.status()
    assert rig.status_file.stat().st_ino == first
    rig.ask_to_drain()
    assert (await rig.status())["ready_to_stop"] is True

    monkeypatch.setattr("src.operations.control._REPEAT", 0.0)
    rig.status_file.unlink()
    assert (await rig.status())["ready_to_stop"] is True


async def test_a_status_that_cannot_be_written_does_not_end_the_loop(
    rig: _Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("src.operations.control._INTERVAL", 0.01)
    rig.status_file.mkdir(parents=True)
    with structlog.testing.capture_logs() as logs:
        running = asyncio.create_task(rig.control.run())
        await eventually(lambda: len(logs) > 1)
        assert {entry["event"] for entry in logs} == {"runner_status_not_written"}
        rig.status_file.rmdir()
        await eventually(rig.status_file.is_file)
    running.cancel()
    await asyncio.wait({running})
