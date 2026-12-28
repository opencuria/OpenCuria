"""Shared workspaces: status and sharing events reach everyone who sees them."""

from __future__ import annotations

import asyncio
from typing import Any
from unittest.mock import AsyncMock

import pytest
from django.contrib.auth import get_user_model

from apps.organizations.models import Organization
from apps.runners.models.workspaces import Workspace
from apps.runners.repositories.workspaces import WorkspaceRepository
from apps.runners.services.infra.frontend_bus import FrontendBusService
from common.workspace_sharing import WorkspaceSharing
from tests.apps.runners.factories import create_member, create_org


@pytest.fixture
def bus() -> FrontendBusService:
    return FrontendBusService(workspaces=WorkspaceRepository)


@pytest.fixture
def members(workspace: Workspace, organization: Organization) -> list[Any]:
    """The owner (a member too), two more members and an inactive member.

    Members of other organizations never hear about the workspace.
    """
    create_member(organization, workspace.created_by)
    first, second = create_member(organization), create_member(organization)
    inactive = create_member(organization)
    get_user_model().objects.filter(pk=inactive.pk).update(is_active=False)
    create_member(create_org("elsewhere"))
    return [first, second]


def _share(workspace: Workspace, sharing: str) -> None:
    workspace.sharing = sharing
    workspace.save(update_fields=["sharing"])


def _recipients(frontend: AsyncMock) -> list[tuple[str, ...]]:
    return [call.kwargs.get("user_ids", ()) for call in frontend.await_args_list]


def _ids(*users: Any) -> set[str]:
    return {str(user.id) for user in users}


@pytest.mark.django_db
@pytest.mark.parametrize(
    "sharing",
    [WorkspaceSharing.PREVIEWS, WorkspaceSharing.USE, WorkspaceSharing.MANAGE],
)
def test_status_of_a_shared_workspace_reaches_every_active_member(
    bus: FrontendBusService,
    frontend: AsyncMock,
    workspace: Workspace,
    members: list[Any],
    sharing: str,
    django_capture_on_commit_callbacks: Any,
) -> None:
    _share(workspace, sharing)
    with django_capture_on_commit_callbacks(execute=True):
        bus.forward_workspace_status(workspace, status="running")

    [user_ids] = _recipients(frontend)
    owner = str(workspace.created_by_id)
    # The owner comes first and once; nobody else is named twice.
    assert user_ids[0] == owner
    assert len(user_ids) == len(set(user_ids))
    assert set(user_ids) == {owner} | _ids(*members)


@pytest.mark.django_db
def test_status_of_a_private_workspace_reaches_only_the_owner_without_queries(
    bus: FrontendBusService,
    frontend: AsyncMock,
    workspace: Workspace,
    members: list[Any],
    django_assert_num_queries: Any,
    django_capture_on_commit_callbacks: Any,
) -> None:
    with (
        django_capture_on_commit_callbacks(execute=True),
        django_assert_num_queries(0),
    ):
        bus.forward_workspace_status(workspace, status="running")

    assert _recipients(frontend) == [(str(workspace.created_by_id),)]


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("previous", "current"),
    [
        (WorkspaceSharing.PRIVATE, WorkspaceSharing.PREVIEWS),
        (WorkspaceSharing.USE, WorkspaceSharing.PRIVATE),
        (WorkspaceSharing.MANAGE, WorkspaceSharing.USE),
    ],
)
def test_a_sharing_change_reaches_who_saw_or_now_sees_the_workspace(
    bus: FrontendBusService,
    frontend: AsyncMock,
    workspace: Workspace,
    members: list[Any],
    previous: str,
    current: str,
    django_capture_on_commit_callbacks: Any,
) -> None:
    """Members who lose the workspace learn it too, so their lists drop it."""
    _share(workspace, current)
    with django_capture_on_commit_callbacks(execute=True):
        bus.forward_sharing_change(workspace, previous)

    [call] = frontend.await_args_list
    event, payload, room = call.args
    assert str(event) == "workspace:sharing_changed"
    assert payload == {"workspace_id": str(workspace.id), "sharing": current}
    assert room == str(workspace.id)
    user_ids = call.kwargs["user_ids"]
    assert len(user_ids) == len(set(user_ids))
    assert set(user_ids) == {str(workspace.created_by_id)} | _ids(*members)


@pytest.mark.django_db
def test_a_private_workspace_staying_private_tells_only_the_owner(
    bus: FrontendBusService,
    frontend: AsyncMock,
    workspace: Workspace,
    members: list[Any],
    django_capture_on_commit_callbacks: Any,
) -> None:
    with django_capture_on_commit_callbacks(execute=True):
        bus.forward_sharing_change(workspace, WorkspaceSharing.PRIVATE)

    assert _recipients(frontend) == [(str(workspace.created_by_id),)]


@pytest.mark.django_db
def test_an_unknown_stored_sharing_is_refused_before_anything_is_sent(
    bus: FrontendBusService, frontend: AsyncMock, workspace: Workspace
) -> None:
    workspace.sharing = "everyone"
    with pytest.raises(ValueError, match="Unknown workspace sharing"):
        bus.forward_sharing_change(workspace, WorkspaceSharing.PRIVATE)
    assert frontend.await_count == 0


async def _announce(
    bus: FrontendBusService, workspace: Workspace, previous: str
) -> None:
    """Announce a change and let the scheduled frontend delivery finish."""
    await bus.announce_sharing(workspace, previous)
    for _ in range(3):
        await asyncio.sleep(0)


# Async ORM calls use separate connections and need committed fixture data.
@pytest.mark.django_db(transaction=True)
@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("previous", "current", "closes"),
    [
        (WorkspaceSharing.USE, WorkspaceSharing.PREVIEWS, True),
        (WorkspaceSharing.MANAGE, WorkspaceSharing.PRIVATE, True),
        (WorkspaceSharing.USE, WorkspaceSharing.PRIVATE, True),
        (WorkspaceSharing.MANAGE, WorkspaceSharing.USE, False),
        (WorkspaceSharing.USE, WorkspaceSharing.MANAGE, False),
        (WorkspaceSharing.PREVIEWS, WorkspaceSharing.PRIVATE, False),
        (WorkspaceSharing.PRIVATE, WorkspaceSharing.USE, False),
    ],
)
async def test_announcing_closes_the_shared_room_only_when_use_is_lost(
    bus: FrontendBusService,
    frontend: AsyncMock,
    workspace: Workspace,
    members: list[Any],
    monkeypatch: pytest.MonkeyPatch,
    previous: str,
    current: str,
    closes: bool,
) -> None:
    close_room, checked = AsyncMock(), []
    monkeypatch.setattr("common.realtime.close_shared_workspace_room", close_room)
    monkeypatch.setattr(
        "apps.runners.services.infra.frontend_bus.announce_changed_sharing",
        checked.append,
    )
    workspace.sharing = current
    await workspace.asave(update_fields=["sharing"])

    await _announce(bus, workspace, previous)

    if closes:
        close_room.assert_awaited_once_with(
            str(workspace.id), owner_id=str(workspace.created_by_id)
        )
    else:
        close_room.assert_not_awaited()
    # Open desktops, previews and apps check their access after every change.
    assert checked == [str(workspace.id)]
    [call] = frontend.await_args_list
    assert str(call.args[0]) == "workspace:sharing_changed"
    assert set(call.kwargs["user_ids"]) == {str(workspace.created_by_id)} | _ids(
        *members
    )


@pytest.mark.django_db(transaction=True)
@pytest.mark.asyncio
async def test_the_shared_room_closes_before_the_change_is_announced(
    bus: FrontendBusService,
    workspace: Workspace,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Former members leave the live events before anyone reloads."""
    order: list[str] = []

    async def close_room(workspace_id: str, *, owner_id: str) -> None:
        order.append("close")

    async def emit(*args: object, **kwargs: object) -> None:
        order.append("announce")

    monkeypatch.setattr("common.realtime.close_shared_workspace_room", close_room)
    monkeypatch.setattr("common.realtime.emit_to_frontend", emit)
    workspace.sharing = WorkspaceSharing.PRIVATE
    await workspace.asave(update_fields=["sharing"])

    await _announce(bus, workspace, WorkspaceSharing.MANAGE)

    assert order == ["close", "announce"]
