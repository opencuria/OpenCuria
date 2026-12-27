"""The managed MCP relay round-trips JSON-RPC between Codex and the dispatcher.

The relay server and client run as local processes, the way the runner starts
them in a Linux guest; only the workspace accessor is replaced.
"""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path, PurePosixPath
from typing import Any
from unittest.mock import AsyncMock

import pytest
from typing_extensions import override

from apps.harness.access.base import WorkspaceByteStream
from apps.harness.access.guest import LINUX_GUEST
from apps.harness.access.process_launch import ProcessStreamLaunch
from apps.harness.engines.codex.mcp_bridge import (
    ManagedMcpBridge,
    ManagedMcpCalls,
    relay_socket_path,
)
from tests.apps.harness.support.fakes import FakeAccessor
from tests.support.rendered_logs import SECRET, rendered_logs


class _LocalStream(WorkspaceByteStream):
    """Byte stream of a local process, shaped like the runner's process streams."""

    def __init__(self, process: asyncio.subprocess.Process) -> None:
        super().__init__("workspace", "relay")
        self.process = process

    @override
    async def receive(self) -> bytes:
        assert self.process.stdout is not None
        return await self.process.stdout.read(65536)

    @override
    async def send(self, data: bytes) -> None:
        assert self.process.stdin is not None
        self.process.stdin.write(data)
        await self.process.stdin.drain()

    @override
    async def send_eof(self) -> None:
        assert self.process.stdin is not None
        if not self.process.stdin.is_closing():
            self.process.stdin.close()

    @override
    async def wait_closed(self) -> int:
        return await self.process.wait()

    @override
    async def aclose(self) -> None:
        await self.send_eof()
        await asyncio.wait_for(self.process.wait(), 5)


class _LocalAccessor(FakeAccessor):
    """Starts helper processes on this host instead of in a workspace."""

    def __init__(self) -> None:
        super().__init__()
        self.opened: list[dict[str, Any]] = []

    @override
    async def open_process(self, launch: ProcessStreamLaunch) -> WorkspaceByteStream:
        self.opened.append(
            {
                "argv": launch.command,
                "env": launch.env,
                "owner": launch.owner,
                "profile": launch.process_profile,
            }
        )
        process = await asyncio.create_subprocess_exec(
            sys.executable,
            *launch.command[1:],
            cwd=launch.workdir,
            env=launch.env,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
        )
        return _LocalStream(process)


async def _call(
    client: asyncio.subprocess.Process, identifier: int, name: str
) -> dict[str, Any]:
    """Send one tools/call through the relay client and read its reply."""
    assert client.stdin is not None
    assert client.stdout is not None
    request = {
        "jsonrpc": "2.0",
        "id": identifier,
        "method": "tools/call",
        "params": {"name": name, "arguments": {}},
    }
    client.stdin.write((json.dumps(request) + "\n").encode())
    await client.stdin.drain()
    reply: dict[str, Any] = json.loads(
        await asyncio.wait_for(client.stdout.readline(), 5)
    )
    return reply


async def test_relay_runs_as_owned_helper_and_dispatches_only_offered_tools(
    tmp_path: Path,
) -> None:
    accessor = _LocalAccessor()
    owner = {"lease_id": "agent-lease", "epoch": "epoch"}
    invoke = AsyncMock(return_value={"content": [{"type": "text", "text": "ok"}]})
    bridge = ManagedMcpBridge(
        [{"name": "allowed", "inputSchema": {"type": "object"}}], invoke
    )
    client = None
    try:
        config = await asyncio.wait_for(bridge.start(accessor, str(tmp_path), owner), 5)
        socket_path = Path(config["args"][-1])
        assert accessor.opened[0]["owner"] == owner
        assert accessor.opened[0]["profile"] == "helper"
        assert accessor.opened[0]["env"] == {}
        assert config["command"] == LINUX_GUEST.native_python
        client = await asyncio.create_subprocess_exec(
            sys.executable,
            *config["args"],
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
        )

        allowed = await _call(client, 1, "allowed")
        forbidden = await _call(client, 2, "forbidden")

        assert allowed["result"]["content"][0]["text"] == "ok"
        assert forbidden["result"]["isError"]
        invoke.assert_awaited_once()
        assert invoke.call_args.args[0]["tool"] == "allowed"
        # Codex closing its side ends the client; the relay keeps serving.
        assert client.stdin is not None
        client.stdin.close()
        assert await asyncio.wait_for(client.wait(), 5) == 0
    finally:
        await bridge.close()
        if client is not None:
            if client.returncode is None:
                client.kill()
            await client.communicate()
    assert not socket_path.parent.exists()


async def test_a_call_that_is_never_answered_does_not_delay_the_end(
    tmp_path: Path,
) -> None:
    """A turn that leaves its worker puts its open calls off."""
    called = asyncio.Event()

    async def never(_request: dict[str, Any]) -> dict[str, Any]:
        called.set()
        await asyncio.Event().wait()
        return {}

    schemas: list[dict[str, Any]] = [{"name": "ask", "inputSchema": {}}]
    bridge = ManagedMcpBridge(schemas, never)
    client = None
    try:
        config = await bridge.start(_LocalAccessor(), str(tmp_path), {})
        client = await asyncio.create_subprocess_exec(
            sys.executable,
            *config["args"],
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
        )
        assert client.stdin is not None
        client.stdin.write(b'{"id":1,"method":"tools/call","params":{"name":"ask"}}\n')
        await asyncio.wait_for(called.wait(), 5)
        await bridge.close()
        assert await asyncio.wait_for(client.communicate(), 5) == (b"", None)
    finally:
        await bridge.close()
        if client is not None and client.returncode is None:
            client.kill()
            await client.wait()
    assert not Path(config["args"][-1]).parent.exists()


async def test_a_call_of_an_agent_that_ended_is_refused_at_once() -> None:
    """It must not keep the calls of the others waiting."""
    calls = ManagedMcpCalls()
    calls.observe({"threadId": "child", "turnId": "turn"}, "call", "tool")
    params = {
        "sourceThreadId": "child",
        "sourceTurnId": "turn",
        "sourceCallId": "call",
        "tool": "tool",
    }
    waiting = asyncio.create_task(calls.claim(params, lambda: "root"))
    await asyncio.sleep(0)
    calls.scope_started("child:turn")
    calls.scope_finished("child", "turn")
    with pytest.raises(RuntimeError, match="has ended"):
        await asyncio.wait_for(waiting, 1)


def _guest(*parts: str) -> str:
    """Return an absolute guest path built from its segments."""
    return str(PurePosixPath("/", *parts))


def test_the_relay_socket_must_be_its_mkdtemp_rpc_path() -> None:
    """Regression (BE-1): the reported path is checked structurally.

    Only ``/tmp/opencuria-mcp-<suffix>/rpc`` is accepted; traversal, other
    folders and prefix look-alikes are rejected.
    """
    valid = _guest("tmp", "opencuria-mcp-ab_12", "rpc")
    assert relay_socket_path(valid) == valid
    for path in (
        _guest("tmp", "opencuria-mcp-ab12", "..", "..", "etc", "rpc"),
        _guest("tmp", "opencuria-mcp-..", "rpc"),
        _guest("tmp", "opencuria-mcp-ab12", "rpc", "extra"),
        _guest("tmp", "opencuria-mcp-ab12", "socket"),
        _guest("var", "tmp", "opencuria-mcp-ab12", "rpc"),
        _guest("tmp", "opencuria-mcp-AB12", "rpc"),
        _guest("tmp", "opencuria-mcp-", "rpc"),
        _guest("tmp", "opencuria-mcp-ab12-x", "rpc"),
        "tmp/opencuria-mcp-ab12/rpc",
        None,
    ):
        with pytest.raises(ValueError, match="invalid socket path"):
            relay_socket_path(path)


async def test_a_failed_request_is_answered_and_logged_without_text() -> None:
    invoke = AsyncMock(side_effect=RuntimeError(f"tool quoted {SECRET}"))
    bridge = ManagedMcpBridge(
        [{"name": "allowed", "inputSchema": {"type": "object"}}], invoke
    )
    request = {"method": "tools/call", "params": {"name": "allowed"}}

    with rendered_logs() as logs:
        reply = await bridge._respond(7, request)

    assert reply["id"] == 7
    assert "error" in reply
    assert SECRET not in json.dumps(reply)
    logs.assert_secret_safe("codex_managed_mcp_request_failed")
