"""Fixtures for the runners REST API."""

from __future__ import annotations

from unittest.mock import AsyncMock

import pytest

from apps.organizations.models import MembershipRole
from apps.runners.services.composition import get_runner_service
from apps.runners.tests.factories import create_member


@pytest.fixture
def owner(user, organization):
    """The default user as a plain member; owns ``workspace``."""
    return create_member(organization, user)


@pytest.fixture
def admin(organization):
    """An organization admin who owns no workspace."""
    return create_member(organization, role=MembershipRole.ADMIN)


@pytest.fixture
def colleague(organization):
    """Another plain member of the organization."""
    return create_member(organization)


@pytest.fixture
def emit(monkeypatch) -> AsyncMock:
    """Replace only the runner transport of the process-wide runner service."""
    emit = AsyncMock()
    monkeypatch.setattr(get_runner_service().runner_transport, "emit_to_runner", emit)
    return emit


@pytest.fixture
def disconnect(monkeypatch) -> AsyncMock:
    """Replace closing a runner's Socket.IO session on any backend process."""
    disconnect = AsyncMock()
    monkeypatch.setattr(get_runner_service().runner_transport, "disconnect", disconnect)
    return disconnect
