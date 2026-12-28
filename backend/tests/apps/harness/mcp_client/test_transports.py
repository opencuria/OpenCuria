"""Opening the built-in server's transport for the run it serves."""

from __future__ import annotations

import uuid
from collections.abc import AsyncGenerator, Iterator
from contextlib import AbstractAsyncContextManager, AsyncExitStack, asynccontextmanager

import anyio
import pytest
from mcp.shared.message import SessionMessage

from apps.harness.access.base import MissingAccessor
from apps.harness.mcp_client import builtin
from apps.harness.mcp_client.builtin import BuiltinServer, register_builtin_server
from apps.harness.mcp_client.discovery import McpServerHealthError
from apps.harness.mcp_client.transports import (
    BuiltinScope,
    TransportTarget,
    open_transport,
)
from apps.harness.permissions.approvals import Approval

WORKSPACE, ORGANIZATION = uuid.uuid4(), uuid.uuid4()


@pytest.fixture(autouse=True)
def restore_registration() -> Iterator[None]:
    previous = builtin._registration.opener
    yield
    builtin._registration.opener = previous


async def no_approval(_tool: str, _arguments: dict[str, object]) -> Approval | None:
    return None


def target(user_id: str = "") -> TransportTarget:
    return TransportTarget(
        desc="opencuria/mcp",
        kind="builtin",
        builtin=BuiltinScope(WORKSPACE, ORGANIZATION, "chat", "build", user_id),
    )


async def test_the_builtin_server_opens_for_the_member_who_started_the_run() -> None:
    send_reply, read = anyio.create_memory_object_stream[SessionMessage | Exception]()
    write, receive_request = anyio.create_memory_object_stream[SessionMessage]()
    server = BuiltinServer(streams=(read, write), approval=no_approval)
    calls: list[tuple[uuid.UUID, uuid.UUID, str, str, str]] = []

    def opener(
        workspace_id: uuid.UUID,
        organization_id: uuid.UUID,
        *,
        session_id: str = "",
        mode: str = "",
        user_id: str = "",
    ) -> AbstractAsyncContextManager[BuiltinServer]:
        calls.append((workspace_id, organization_id, session_id, mode, user_id))

        @asynccontextmanager
        async def run() -> AsyncGenerator[BuiltinServer, None]:
            yield server

        return run()

    register_builtin_server(opener)
    async with AsyncExitStack() as stack:
        opened = await open_transport(stack, MissingAccessor("ws"), target("42"))

    assert opened.streams == server.streams
    assert opened.approval_check is no_approval
    assert calls == [(WORKSPACE, ORGANIZATION, "chat", "build", "42")]
    for stream in (send_reply, read, write, receive_request):
        stream.close()


async def test_a_refused_builtin_server_fails_its_health_check() -> None:
    def opener(
        workspace_id: uuid.UUID,
        organization_id: uuid.UUID,
        *,
        session_id: str = "",
        mode: str = "",
        user_id: str = "",
    ) -> AbstractAsyncContextManager[BuiltinServer]:
        raise LookupError(f"user {user_id} may no longer use the workspace")

    register_builtin_server(opener)
    async with AsyncExitStack() as stack:
        with pytest.raises(
            McpServerHealthError, match=r"could not start \(LookupError\)"
        ):
            await open_transport(stack, MissingAccessor("ws"), target("42"))
        with pytest.raises(McpServerHealthError, match="has no workspace"):
            await open_transport(
                stack,
                MissingAccessor("ws"),
                TransportTarget(desc="opencuria/mcp", kind="builtin"),
            )
