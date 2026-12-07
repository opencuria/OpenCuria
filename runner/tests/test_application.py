"""The composition root: journal, evidence, executor and transport wiring."""

from __future__ import annotations

from collections.abc import Iterator
from unittest.mock import AsyncMock

import pytest

from src.application import RunnerApplication
from src.config import RunnerSettings
from src.interfaces.websocket.interface import WebSocketInterface
from src.operations.commands import LifecycleCommands
from src.service import WorkspaceService
from src.services.operation_journal import Journal
from tests.support.runtime import FakeRuntime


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


def test_desktop_leases_share_the_inventory_epoch_of_the_transport(
    application, service, settings
):
    interface = application.interface

    assert isinstance(interface, WebSocketInterface)
    assert service.streams.epoch == interface._inventory_epoch
    assert service.desktop.epoch == interface._inventory_epoch
    assert service.registry.desktop_manager is service.desktop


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


async def test_start_and_stop_drive_the_transport_and_release_the_journal(
    service, settings
):
    application = RunnerApplication(service, settings)
    start = application.interface.start = AsyncMock()
    stop = application.interface.stop = AsyncMock()

    await application.start()
    await application.stop()

    start.assert_awaited_once_with()
    stop.assert_awaited_once_with()
    _assert_lock_free(settings.state_dir)


async def test_the_journal_is_released_even_when_the_transport_fails_to_stop(
    service, settings
):
    application = RunnerApplication(service, settings)
    application.interface.stop = AsyncMock(side_effect=ConnectionError("gone"))

    with pytest.raises(ConnectionError):
        await application.stop()
    _assert_lock_free(settings.state_dir)
