"""Shared fixtures for the runners app."""

from __future__ import annotations

import os
from unittest.mock import AsyncMock

import pytest

from apps.organizations.models import Organization
from apps.runners.enums import RunnerStatus
from apps.runners.models.images import ImageDefinition
from apps.runners.models.runners import Runner
from apps.runners.models.workspaces import Workspace
from apps.runners.services.composition import RunnerService
from common.workspace_lifecycle import WorkspaceStatus
from tests.apps.runners.factories import (
    create_org,
    create_runner,
    create_user,
    create_workspace,
)

# Allow sync ORM calls from async test functions (Django safety check).
os.environ["DJANGO_ALLOW_ASYNC_UNSAFE"] = "true"


@pytest.fixture
def frontend(monkeypatch: pytest.MonkeyPatch) -> AsyncMock:
    """Observe the production frontend transport without sending Socket.IO events."""
    emit = AsyncMock()
    monkeypatch.setattr("common.realtime.emit_to_frontend", emit)
    return emit


@pytest.fixture
def sio_mock() -> AsyncMock:
    """Runner Socket.IO server double."""
    return AsyncMock()


@pytest.fixture
def service(sio_mock: AsyncMock) -> RunnerService:
    """RunnerService whose runner transport is ``sio_mock``."""
    return RunnerService(sio_server=sio_mock)


@pytest.fixture
def organization(db) -> Organization:
    """Default organization for runner/workspace fixtures."""
    return create_org("test-org")


@pytest.fixture
def user(db):
    """Default user for workspace fixtures."""
    return create_user("runner-tests")


@pytest.fixture
def runner(organization: Organization) -> Runner:
    """An online runner with a connected session."""
    return create_runner(organization, name="test-runner", sid="test-sid-123")


@pytest.fixture
def offline_runner(organization: Organization) -> Runner:
    """An offline runner."""
    return create_runner(
        organization, name="offline-runner", status=RunnerStatus.OFFLINE
    )


@pytest.fixture
def workspace(runner: Runner, user) -> Workspace:
    """A running workspace."""
    return create_workspace(
        runner=runner,
        name="Fixture Workspace",
        status=WorkspaceStatus.RUNNING,
        created_by=user,
    )


@pytest.fixture
def stopped_workspace(runner: Runner, user) -> Workspace:
    """A stopped workspace."""
    return create_workspace(
        runner=runner,
        name="Stopped Fixture Workspace",
        status=WorkspaceStatus.STOPPED,
        created_by=user,
    )


@pytest.fixture
def definition(runner: Runner) -> ImageDefinition:
    """An organization recipe on the runner's organization."""
    return ImageDefinition.objects.create(
        name="Generation recipe", organization=runner.organization, packages=["git"]
    )
