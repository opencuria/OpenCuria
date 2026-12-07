"""Tests for the command that runs the independent execution worker."""

from __future__ import annotations

import signal

import pytest
from django.core.management import call_command

from config.management.commands import execute_harness


class _Worker:
    """Records the lifetime calls; optionally stops itself with a signal."""

    def __init__(self, *, stop_with: signal.Signals | None, fail: bool = False):
        self.calls: list[str] = []
        self.stop_with = stop_with
        self.fail = fail

    async def start(self) -> None:
        self.calls.append("start")
        if self.fail:
            raise RuntimeError("ownership taken")
        if self.stop_with is not None:
            signal.raise_signal(self.stop_with)

    async def stop(self) -> None:
        self.calls.append("stop")


@pytest.fixture
def composed(monkeypatch: pytest.MonkeyPatch) -> list[object]:
    """Replace the live service and record how the command composes it."""
    events: list[object] = []
    service = object()
    monkeypatch.setattr(
        execute_harness, "create_default_harness_service", lambda: service
    )
    monkeypatch.setattr(
        execute_harness,
        "configure_execution_service",
        lambda value: events.append(("configured", value is service)),
    )
    events.append(service)
    return events


@pytest.mark.parametrize("signum", [signal.SIGTERM, signal.SIGINT])
def test_a_stop_signal_ends_the_worker_lifetime(
    monkeypatch: pytest.MonkeyPatch, composed: list[object], signum: signal.Signals
) -> None:
    """The worker runs until SIGINT or SIGTERM, then stops before the exit."""
    worker = _Worker(stop_with=signum)
    built: list[object] = []

    def create(service: object) -> _Worker:
        built.append(service)
        return worker

    monkeypatch.setattr(execute_harness, "create_execution_worker", create)

    call_command("execute_harness")

    assert worker.calls == ["start", "stop"]
    assert composed[1:] == [("configured", True)]
    assert built == [composed[0]]


def test_a_failed_start_still_stops_the_worker(
    monkeypatch: pytest.MonkeyPatch, composed: list[object]
) -> None:
    """Startup errors propagate after the worker released what it started."""
    del composed
    worker = _Worker(stop_with=None, fail=True)
    monkeypatch.setattr(execute_harness, "create_execution_worker", lambda _: worker)

    with pytest.raises(RuntimeError, match="ownership taken"):
        call_command("execute_harness")

    assert worker.calls == ["start", "stop"]
