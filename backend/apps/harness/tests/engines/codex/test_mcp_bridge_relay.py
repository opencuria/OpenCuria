"""The managed MCP relay round-trips JSON-RPC between Codex and the dispatcher.

The relay server and client run as local processes, the way the runner starts
them in a Linux guest; only the workspace accessor is replaced.
"""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path
from typing import Any, Unpack
from unittest.mock import AsyncMock

from typing_extensions import override

from apps.harness.access.base import (
    OpenProcessOptions,
    WorkspaceByteStream,
)
from apps.harness.access.guest import HARNESS_WORKSPACE_ROOT, LINUX_GUEST
from apps.harness.engines.codex.mcp_bridge import ManagedMcpBridge
from apps.harness.tests.fakes import FakeAccessor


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
    async def open_process(
        self,
        command: list[str],
        workdir: str = HARNESS_WORKSPACE_ROOT,
        env: dict[str, str] | None = None,
        timeout: float | None = None,
        **options: Unpack[OpenProcessOptions],
    ) -> WorkspaceByteStream:
        owner = options.get("owner")
        process_profile = options.get("process_profile")
        self.opened.append(
            {"argv": command, "env": env, "owner": owner, "profile": process_profile}
        )
        process = await asyncio.create_subprocess_exec(
            sys.executable,
            *command[1:],
            cwd=workdir,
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
