"""Tests for the registration point of the built-in MCP server."""

from __future__ import annotations

import uuid
from collections.abc import AsyncGenerator, Iterator
from contextlib import AbstractAsyncContextManager, asynccontextmanager

import anyio
import pytest
from mcp.shared.message import SessionMessage

from apps.harness.mcp_client import builtin
from apps.harness.mcp_client.builtin import (
    BuiltinServer,
    open_builtin_server,
    register_builtin_server,
)
from apps.harness.permissions.approvals import Approval


@pytest.fixture(autouse=True)
def restore_registration() -> Iterator[None]:
    previous = builtin._registration.opener
    yield
    builtin._registration.opener = previous


def test_opening_without_a_registered_server_fails() -> None:
    builtin._registration.opener = None
    with pytest.raises(RuntimeError, match="No built-in MCP server registered"):
        open_builtin_server(uuid.uuid4(), uuid.uuid4(), session_id="s", mode="plan")


async def test_registered_opener_gets_the_run_scope() -> None:
    calls: list[tuple[uuid.UUID, uuid.UUID, str, str, str]] = []

    async def no_approval(_tool: str, _arguments: dict[str, object]) -> Approval | None:
        return None

    send_reply, read = anyio.create_memory_object_stream[SessionMessage | Exception]()
    write, receive_request = anyio.create_memory_object_stream[SessionMessage]()
    server = BuiltinServer(streams=(read, write), approval=no_approval)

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
    workspace, organization = uuid.uuid4(), uuid.uuid4()
    async with open_builtin_server(
        workspace, organization, session_id="chat", mode="build", user_id="7"
    ) as opened:
        assert opened is server
    # Without a user the server acts for the workspace owner.
    async with open_builtin_server(
        workspace, organization, session_id="chat", mode="plan"
    ) as opened:
        assert opened is server
    assert calls == [
        (workspace, organization, "chat", "build", "7"),
        (workspace, organization, "chat", "plan", ""),
    ]
    for stream in (send_reply, read, write, receive_request):
        stream.close()
