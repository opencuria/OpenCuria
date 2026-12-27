"""Tests for the command that runs an execution worker."""

from __future__ import annotations

import asyncio
import signal
from collections.abc import Callable

import pytest
from django.core.management import call_command

from apps.harness.contracts.workers import WorkerIdentity
from config.management.commands import execute_harness


class _Worker:
    """Records the lifetime calls and begins the end the test asks for."""

    def __init__(self, begin_end: Callable[[_Worker], None]) -> None:
        self.calls: list[str] = []
        self.identity: WorkerIdentity | None = None
        self.begin_end = begin_end
        self.drained = asyncio.Event()

    async def start(self) -> None:
        self.calls.append("start")
        self.begin_end(self)

    async def wait_drained(self) -> None:
        await self.drained.wait()

    async def stop(self) -> None:
        self.calls.append("stop")


@pytest.fixture
def run(monkeypatch: pytest.MonkeyPatch) -> Callable[..., _Worker]:
    """Run the command with a worker that ends as told."""
    named: list[WorkerIdentity] = []
    monkeypatch.setattr(execute_harness, "name_database_clients", named.append)

    def execute(begin_end: Callable[[_Worker], None]) -> _Worker:
        worker = _Worker(begin_end)

        def create(identity: WorkerIdentity) -> _Worker:
            # Named before anything connects to the database.
            assert named == [identity]
            worker.identity = identity
            return worker

        monkeypatch.setattr(execute_harness, "create_execution_worker", create)
        call_command("execute_harness")
        return worker

    return execute


@pytest.mark.parametrize("signum", [signal.SIGTERM, signal.SIGINT])
def test_a_stop_signal_ends_the_worker_lifetime(run, signum: signal.Signals) -> None:
    """The worker runs until SIGINT or SIGTERM, then stops before the exit."""
    worker = run(lambda _: signal.raise_signal(signum))
    assert worker.calls == ["start", "stop"]


def test_a_replaced_worker_ends_by_itself(run) -> None:
    """It returns normally: exit code 0, so nothing restarts it."""
    worker = run(lambda worker: worker.drained.set())
    assert worker.calls == ["start", "stop"]


def test_the_worker_carries_its_release_and_version(run, settings) -> None:
    settings.OPENCURIA_RELEASE = "1.4.0-abc"
    settings.OPENCURIA_VERSION = "1.4.0"
    first = run(lambda worker: worker.drained.set()).identity
    assert first is not None
    assert (first.release, first.version) == ("1.4.0-abc", "1.4.0")


def test_a_failed_start_still_stops_the_worker(run) -> None:
    """Startup errors propagate after the worker released what it started."""
    started: list[_Worker] = []

    def fail(worker: _Worker) -> None:
        started.append(worker)
        raise RuntimeError("no transport")

    with pytest.raises(RuntimeError, match="no transport"):
        run(fail)
    assert started[0].calls == ["start", "stop"]
