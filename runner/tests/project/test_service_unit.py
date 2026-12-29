"""The systemd unit fits what the runner does when it starts and stops."""

from __future__ import annotations

import configparser
from pathlib import Path

from typing_extensions import override

from src import main
from src.config import RunnerSettings
from src.interfaces.websocket import interface, requests

_UNIT = Path(__file__).parents[2] / "systemd" / "opencuria-runner.service"


class _Unit(configparser.RawConfigParser):
    """A unit file, whose names have capitals."""

    @override
    def optionxform(self, optionstr: str) -> str:
        return optionstr


def _service() -> configparser.SectionProxy:
    unit = _Unit(strict=False)
    unit.read_string(_UNIT.read_text())
    assert unit["Unit"]["StartLimitIntervalSec"] == "0"
    return unit["Service"]


def test_the_runner_ends_by_itself_before_systemd_ends_it() -> None:
    service = _service()
    assert (service["Type"], service["KillMode"]) == ("notify", "mixed")
    steps = (
        interface._LIFECYCLE_TIMEOUT,
        requests._DRAIN_TIMEOUT,
        RunnerSettings().stream_shutdown_timeout,
    )
    assert sum(steps) < main._STOP_TIMEOUT < int(service["TimeoutStopSec"])


def test_a_hanging_runner_is_replaced_without_writing_its_memory_down() -> None:
    service = _service()
    assert service["Restart"] == "always"
    assert int(service["WatchdogSec"]) >= 60
    assert service["WatchdogSignal"] == "SIGKILL"
