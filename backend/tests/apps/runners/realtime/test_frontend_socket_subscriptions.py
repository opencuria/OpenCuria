"""Workspace subscriptions: owners and members watch a workspace in separate rooms."""

from __future__ import annotations

import asyncio
from collections import defaultdict
from unittest.mock import AsyncMock, call

import pytest
import socketio
from django.db import OperationalError

from apps.runners.realtime import frontend_socket
from common import realtime
from common.workspace_sharing import WorkspaceAccess, WorkspaceSharing
from tests.apps.harness.support.helpers import poll_until
from tests.apps.runners.factories import create_member

# Async ORM calls use separate connections and need committed fixture data.
pytestmark = pytest.mark.django_db(transaction=True)


@pytest.fixture
def frontend_server(monkeypatch):
    """A /frontend server whose rooms and sessions are observed, not sent."""
    server = socketio.AsyncServer(async_mode="asgi")
    frontend_socket.register_frontend_handlers(server)
    server.enter_room = AsyncMock()
    server.leave_room = AsyncMock()
    sessions: dict[str, dict[str, str]] = {}

    async def get_session(sid: str, namespace: str | None = None) -> dict[str, str]:
        return sessions.get(sid, {})

    server.get_session = AsyncMock(side_effect=get_session)
    monkeypatch.setattr(realtime, "_frontend_subscriptions", defaultdict(set))
    monkeypatch.setattr(realtime, "_frontend_sid_workspaces", defaultdict(set))
    return server, sessions


async def _subscribe(server, sid: str, workspace_id: str) -> None:
    await server.handlers["/frontend"]["frontend:subscribe_workspace"](
        sid, {"workspace_id": workspace_id}
    )


def _share(workspace, sharing: str) -> None:
    workspace.sharing = sharing
    workspace.save(update_fields=["sharing"])


@pytest.mark.parametrize("sharing", list(WorkspaceSharing))
async def test_the_owner_watches_in_the_owner_room(
    frontend_server, workspace, organization, sharing
):
    server, sessions = frontend_server
    owner = create_member(organization, workspace.created_by)
    _share(workspace, sharing)
    sessions["owner-tab"] = {"user_id": str(owner.id)}
    workspace_id = str(workspace.id)

    await _subscribe(server, "owner-tab", workspace_id)

    server.enter_room.assert_awaited_once_with(
        "owner-tab", f"workspace:{workspace_id}", namespace="/frontend"
    )
    assert realtime._frontend_subscriptions[workspace_id] == {"owner-tab"}


@pytest.mark.parametrize("sharing", [WorkspaceSharing.USE, WorkspaceSharing.MANAGE])
async def test_members_who_may_use_it_watch_in_the_shared_room(
    frontend_server, workspace, organization, sharing
):
    server, sessions = frontend_server
    member = create_member(organization)
    _share(workspace, sharing)
    sessions["member-tab"] = {"user_id": str(member.id)}
    workspace_id = str(workspace.id)

    await _subscribe(server, "member-tab", workspace_id)

    server.enter_room.assert_awaited_once_with(
        "member-tab", f"workspace:{workspace_id}:shared", namespace="/frontend"
    )
    assert realtime._frontend_sid_workspaces["member-tab"] == {workspace_id}


@pytest.mark.parametrize(
    "sharing", [WorkspaceSharing.PRIVATE, WorkspaceSharing.PREVIEWS]
)
async def test_members_who_may_not_use_it_are_refused(
    frontend_server, workspace, organization, sharing
):
    """Previews-only members see the workspace over REST, never its live events."""
    server, sessions = frontend_server
    member = create_member(organization)
    _share(workspace, sharing)
    sessions["member-tab"] = {"user_id": str(member.id)}

    await _subscribe(server, "member-tab", str(workspace.id))

    server.enter_room.assert_not_awaited()
    assert not realtime._frontend_sid_workspaces["member-tab"]


async def test_unsubscribing_leaves_both_rooms_even_after_losing_access(
    frontend_server, workspace, organization
):
    """A member whose share was revoked can still leave; nothing is checked."""
    server, sessions = frontend_server
    member = create_member(organization)
    _share(workspace, WorkspaceSharing.USE)
    sessions["member-tab"] = {"user_id": str(member.id)}
    workspace_id = str(workspace.id)
    await _subscribe(server, "member-tab", workspace_id)
    _share(workspace, WorkspaceSharing.PRIVATE)

    await server.handlers["/frontend"]["frontend:unsubscribe_workspace"](
        "member-tab", {"workspace_id": workspace_id}
    )

    assert server.leave_room.await_args_list == [
        call("member-tab", f"workspace:{workspace_id}", namespace="/frontend"),
        call("member-tab", f"workspace:{workspace_id}:shared", namespace="/frontend"),
    ]
    assert workspace_id not in realtime._frontend_subscriptions


class Database:
    """The access read of a subscription while the database may be away."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.away = True
        self.reads = 0
        monkeypatch.setattr(frontend_socket, "_frontend_user_access", self.read)
        monkeypatch.setattr(frontend_socket, "OUTAGE_SECONDS", 5)

    async def read(self, _user_id: int, _workspace_id: str) -> WorkspaceAccess:
        self.reads += 1
        if self.away:
            raise OperationalError("the connection is closed")
        return WorkspaceAccess.OWNER


async def _asks_while_the_database_is_away(server, sessions, database: Database):
    server.disconnect = AsyncMock()
    sessions["tab"] = {"user_id": "7"}
    asking = asyncio.create_task(_subscribe(server, "tab", "ws-1"))
    await poll_until(lambda: database.reads > 1)
    return asking


async def test_a_subscription_outlasts_a_database_outage(frontend_server, monkeypatch):
    server, sessions = frontend_server
    database = Database(monkeypatch)
    asking = await _asks_while_the_database_is_away(server, sessions, database)
    server.enter_room.assert_not_awaited()
    database.away = False
    await asyncio.wait_for(asking, 3)
    server.enter_room.assert_awaited_once_with(
        "tab", "workspace:ws-1", namespace="/frontend"
    )
    assert frontend_socket._joining == {}


@pytest.mark.parametrize("change", ["unsubscribes", "leaves"])
async def test_a_client_that_changed_its_mind_meanwhile_joins_nothing(
    frontend_server, monkeypatch, change
):
    server, sessions = frontend_server
    database = Database(monkeypatch)
    asking = await _asks_while_the_database_is_away(server, sessions, database)
    monkeypatch.setattr(frontend_socket, "get_runner_service", AsyncMock)
    if change == "leaves":
        await server.handlers["/frontend"]["disconnect"]("tab")
    else:
        frontend_socket._joining.pop(("tab", "ws-1"))
    database.away = False
    await asyncio.wait_for(asking, 3)
    server.enter_room.assert_not_awaited()
    server.disconnect.assert_not_awaited()
    assert frontend_socket._joining == {}


async def test_a_client_starts_over_after_an_outage_that_was_too_long(
    frontend_server, monkeypatch
):
    """Only a client that connects again asks for its workspaces again."""
    server, sessions = frontend_server
    database = Database(monkeypatch)
    monkeypatch.setattr(frontend_socket, "OUTAGE_SECONDS", 0.05)
    asking = await _asks_while_the_database_is_away(server, sessions, database)
    with pytest.raises(OperationalError):
        await asyncio.wait_for(asking, 3)
    server.disconnect.assert_awaited_once_with("tab", namespace="/frontend")
    assert frontend_socket._joining == {}
