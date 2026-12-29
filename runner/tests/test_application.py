"""The composition root: journal, evidence, executor and transport wiring."""

from __future__ import annotations

import asyncio
import json
import uuid
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock

import pytest
from typing_extensions import override

from src.application import RunnerApplication
from src.config import RunnerSettings
from src.interfaces.websocket.interface import WebSocketInterface
from src.operations.commands import LifecycleCommands
from src.runtime.base import RuntimeWorkspaceInfo
from src.service import WorkspaceService
from src.services.operation_journal import Journal
from tests.support.runtime import FakeRuntime
from tests.support.waiting import eventually


@pytest.fixture
def settings(tmp_path) -> RunnerSettings:
    return RunnerSettings(state_dir=str(tmp_path / "state"))


@pytest.fixture
def service(settings) -> WorkspaceService:
    return WorkspaceService(FakeRuntime(), settings)


@pytest.fixture
def application(service, settings) -> Iterator[RunnerApplication]:
    application = RunnerApplication(service, settings)
    yield application
    application.journal.close()


def _assert_lock_free(state_dir: str) -> None:
    """Opening the journal again succeeds only after the writer lock is released."""
    Journal(state_dir, defer_recovery=True).close()


def test_lifecycle_effects_persist_through_the_application_journal(
    application, service
):
    evidence = application.evidence

    assert service.journal is application.journal
    assert evidence.journal is application.journal
    assert service.lifecycle.checkpoint_hook == evidence.checkpoint
    assert service.lifecycle.scrub_proof_hook == evidence.scrub_proof
    assert service.images.checkpoint_hook == evidence.checkpoint
    assert service.images.scrub_proof_hook == evidence.scrub_proof


def test_leases_outlive_the_process_and_its_observations_do_not(settings):
    epochs = []
    for _process in range(2):
        service = WorkspaceService(FakeRuntime(), settings)
        application = RunnerApplication(service, settings)
        application.journal.close()
        interface = application.interface
        assert isinstance(interface, WebSocketInterface)
        assert service.streams.epoch == service.desktop.epoch
        assert service.desktop.epoch == interface._desktop_epoch
        assert service.registry.desktop_manager is service.desktop
        epochs.append((service.desktop.epoch, interface._inventory_epoch))

    (first_lease, first_inventory), (second_lease, second_inventory) = epochs
    assert first_lease == second_lease
    assert len({first_lease, first_inventory, second_inventory}) == 3


def test_events_go_to_the_socket_unless_a_publisher_is_given(service, settings):
    publish = AsyncMock()
    application = RunnerApplication(service, settings, publish=publish)
    try:
        commands = application.operations.commands
        assert isinstance(commands, LifecycleCommands)
        assert application.operations.emit is publish
        assert commands._publish_progress is publish
        assert application.operations.observer is service
    finally:
        application.journal.close()

    default = RunnerApplication(WorkspaceService(FakeRuntime(), settings), settings)
    try:
        assert default.operations.emit == default.interface._sio.emit
        assert default.operations.is_connected() is False
    finally:
        default.journal.close()


def test_a_failed_composition_releases_the_journal(service, settings, tmp_path):
    first = RunnerApplication(service, settings)
    other = RunnerSettings(state_dir=str(tmp_path / "other"))
    try:
        with pytest.raises(RuntimeError, match="already configured") as refused:
            RunnerApplication(service, other)
    finally:
        first.journal.close()

    # The traceback keeps the failed constructor's journal alive: only an
    # explicit close can have released its lock.
    assert refused.tb is not None
    _assert_lock_free(other.state_dir)


class _Host(FakeRuntime):
    """A host whose libvirt is there after some attempts."""

    def __init__(self, failures: int = 0) -> None:
        self.failures = failures
        self.attempts = 0

    @override
    async def prepare_host(self) -> None:
        self.attempts += 1
        if self.attempts <= self.failures:
            raise ConnectionRefusedError("/var/run/libvirt/libvirt-sock")

    @override
    async def list_workspaces(self) -> list[RuntimeWorkspaceInfo]:
        return [RuntimeWorkspaceInfo(str(uuid.UUID(int=1)), "guest", "running")]


def _status(settings: RunnerSettings) -> dict[str, Any]:
    status = Path(settings.state_dir) / "control" / "status.json"
    return json.loads(status.read_text()) if status.exists() else {}


async def test_the_transport_starts_once_the_host_is_ready(settings, monkeypatch):
    monkeypatch.setattr("src.application._LONGEST_PAUSE", 0.01)
    monkeypatch.setattr("src.operations.control._INTERVAL", 0.01)
    host = _Host(failures=1)
    service = WorkspaceService(host, settings)
    application = RunnerApplication(service, settings)
    started = asyncio.Event()
    application.interface.start = AsyncMock(side_effect=started.set)

    running = asyncio.create_task(application.start())
    # A libvirt that needs its time is no reason to end, and the installer sees it.
    await eventually(
        lambda: (
            _status(settings).get("error")
            == "The host is not ready: ConnectionRefusedError"
        )
    )
    assert not started.is_set()
    assert not running.done()
    await asyncio.wait_for(started.wait(), 10)
    assert host.attempts == 2
    assert list(service.registry.cached_workspaces()) == [uuid.UUID(int=1)]
    await eventually(lambda: "error" not in _status(settings))
    status = _status(settings)
    assert (status["connected"], status["ready_to_stop"]) == (False, False)
    assert status["version"] == application.interface._version

    await application.stop()
    await running
    _assert_lock_free(settings.state_dir)


async def test_the_journal_is_released_even_when_the_transport_fails_to_stop(
    service, settings
):
    application = RunnerApplication(service, settings)
    application.interface.stop = AsyncMock(side_effect=ConnectionError("gone"))

    with pytest.raises(ConnectionError):
        await application.stop()
    _assert_lock_free(settings.state_dir)
