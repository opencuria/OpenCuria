"""The desktop input a user holds while the backend fills a login for them."""

from __future__ import annotations

import uuid

import pytest

from apps.runners.services.domains.desktop_sessions import DesktopSessionsService
from common.exceptions import ConflictError
from tests.apps.runners.factories import create_member
from tests.apps.runners.services.domains.desktop_fixtures import input_service

pytestmark = pytest.mark.django_db(transaction=True)
VIEWER = uuid.UUID("00000000-0000-4000-8000-000000000001")


@pytest.fixture
def desktop(workspace, user, monkeypatch):
    create_member(workspace.runner.organization, user)
    return input_service(workspace.id, monkeypatch)


def _hold(service, workspace, user, viewer=VIEWER):
    sessions: DesktopSessionsService = service.desktop_sessions
    return sessions.user_input(
        workspace.id,
        user=user,
        organization_id=workspace.runner.organization_id,
        viewer_client_id=viewer,
    )


async def test_takes_the_input_for_the_block_and_gives_it_back(
    desktop, workspace, user
) -> None:
    service, gateway = desktop

    async with _hold(service, workspace, user):
        assert gateway.ledger.owner is not None

    assert gateway.ledger.owner is None
    assert gateway.ledger.calls[-2:] == ["input_acquire", "input_release"]
    # The fill is short: no take-over is announced.
    gateway.emit.assert_not_awaited()


async def test_a_viewer_in_control_keeps_it(desktop, workspace, user) -> None:
    service, gateway = desktop
    await service.desktop_sessions.set_desktop_control(
        workspace.id,
        user=user,
        organization_id=workspace.runner.organization_id,
        viewer_client_id=VIEWER,
        take=True,
    )
    owner = gateway.ledger.owner

    async with _hold(service, workspace, user):
        pass

    assert gateway.ledger.owner == owner
    assert gateway.ledger.calls.count("input_acquire") == 1


async def test_another_users_control_or_a_closed_viewer_refuse(
    desktop, workspace, user
) -> None:
    service, gateway = desktop
    gateway.ledger.busy = True

    with pytest.raises(ConflictError, match="Another user controls the desktop"):
        async with _hold(service, workspace, user):
            raise AssertionError("must not run")

    gateway.ledger.busy = False
    gateway.ledger.lease_state = "released"
    with pytest.raises(ConflictError, match="Open the desktop"):
        async with _hold(service, workspace, user):
            raise AssertionError("must not run")


async def test_gives_the_input_back_when_the_block_fails(
    desktop, workspace, user
) -> None:
    service, gateway = desktop

    with pytest.raises(RuntimeError, match="fill failed"):
        async with _hold(service, workspace, user):
            raise RuntimeError("fill failed")

    assert gateway.ledger.owner is None
