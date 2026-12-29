"""A connected client stays only while its login and its access to what it watches last."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable
from typing import Any

import pytest
import socketio
from asgiref.sync import sync_to_async

from apps.accounts.auth_backends import DjangoJWTBackend
from apps.accounts.services.sessions import LoginSessionService
from apps.organizations.models import Membership
from apps.organizations.services.members import MemberService
from apps.runners.realtime import frontend_socket
from common import realtime
from common.session_watch import announce_ended_session
from common.workspace_sharing import WorkspaceSharing
from tests.apps.harness.support.helpers import poll_until
from tests.apps.runners.factories import create_member
from tests.support.socketio_clients import SocketIoClient

# Async ORM calls use separate connections and need committed fixture data.
pytestmark = pytest.mark.django_db(transaction=True)

Connect = Callable[[Any], Awaitable[SocketIoClient]]


@pytest.fixture
async def connect() -> AsyncIterator[Connect]:
    """Yield how a user's client connects to a server of its own."""
    server = socketio.AsyncServer(async_mode="asgi")
    frontend_socket.register_frontend_handlers(server)
    clients: list[SocketIoClient] = []

    async def connected(user: Any) -> SocketIoClient:
        tokens = await sync_to_async(DjangoJWTBackend().generate_tokens)(user, "")
        client = SocketIoClient(server, "/frontend", {"token": tokens.access_token})
        clients.append(client)
        await client.start()
        assert client.sid
        return client

    yield connected
    for client in clients:
        await client.stop()


async def _watch(client: SocketIoClient, workspace_id: str) -> None:
    await client.emit("frontend:subscribe_workspace", {"workspace_id": workspace_id})
    await poll_until(lambda: realtime.watched_workspaces(client.sid) == [workspace_id])


def _connected(client: SocketIoClient) -> bool:
    return realtime.frontend_user(client.sid) is not None


@pytest.fixture
async def shared(workspace: Any) -> Any:
    """A workspace whose organization's members may use it."""
    workspace.sharing = WorkspaceSharing.USE
    await workspace.asave(update_fields=["sharing"])
    return workspace


async def test_a_removed_member_no_longer_watches_the_workspace(
    connect: Connect, shared: Any, organization: Any
) -> None:
    """Chats, terminals and files of the others went on reaching them before."""
    admin = await sync_to_async(create_member)(organization, role="admin")
    member = await sync_to_async(create_member)(organization)
    theirs, others = await connect(member), await connect(admin)
    for client in (theirs, others):
        await _watch(client, str(shared.id))

    await sync_to_async(MemberService().remove)(admin, organization.id, member.id)

    await poll_until(lambda: not _connected(theirs))
    assert await theirs.packet() == "41/frontend,"
    assert _connected(others)
    # Connecting again works, and joins nothing of the workspace.
    again = await connect(member)
    await again.emit("frontend:subscribe_workspace", {"workspace_id": str(shared.id)})
    await asyncio.sleep(0.1)
    assert realtime.watched_workspaces(again.sid) == []


@pytest.mark.parametrize("withdrawn", ["membership", "sharing", "session"])
async def test_whatever_ends_the_access_ends_the_connection(
    connect: Connect, shared: Any, organization: Any, withdrawn: str
) -> None:
    member = await sync_to_async(create_member)(organization)
    client = await connect(member)
    await _watch(client, str(shared.id))

    if withdrawn == "session":
        await sync_to_async(LoginSessionService().end_all)(member)
    elif withdrawn == "membership":
        await Membership.objects.filter(user=member).adelete()
    else:
        shared.sharing = WorkspaceSharing.PREVIEWS
        await shared.asave(update_fields=["sharing"])
        announce_ended_session(member.id)

    await poll_until(lambda: not _connected(client))


async def test_a_client_stays_while_it_may_use_what_it_watches(
    connect: Connect, shared: Any, organization: Any
) -> None:
    member = await sync_to_async(create_member)(organization)
    client = await connect(member)
    await _watch(client, str(shared.id))

    announce_ended_session(member.id)

    assert await client.hears_nothing(within=0.3)
    assert _connected(client)
