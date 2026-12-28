"""Scripted MCP server processes, workspace streams and prepared plugin runtimes."""

from __future__ import annotations

import asyncio
import json
import uuid
from dataclasses import dataclass, field
from typing import Any

import anyio
import anyio.lowlevel
from typing_extensions import override

from apps.harness.access.base import WorkspaceByteStream
from apps.harness.access.file_types import FileContent
from apps.harness.access.process_launch import ProcessStreamLaunch
from apps.harness.mcp_client.connection import McpServerConnection
from apps.harness.mcp_client.discovery import (
    DiscoveredMcpTool,
    McpTool,
    McpToolConnection,
)
from apps.harness.permissions.approvals import Approval
from apps.harness.tools.base import ToolError, ToolResult
from apps.plugins.services.runtime_snapshot import (
    EffectivePluginSnapshot,
    PluginMcpServerSnapshot,
    PreparedPluginRuntime,
    WorkspacePluginSnapshot,
)
from tests.apps.harness.support.fakes import FakeAccessor


class ByteStreamDouble(WorkspaceByteStream):
    """Base of test byte streams: a WorkspaceByteStream without a runner."""

    def __init__(self, connection_id: str = "conn") -> None:
        super().__init__("workspace", connection_id)

    async def wait_closed(self) -> int | None:
        return None


class ScriptedProcess(ByteStreamDouble):
    """JSON-RPC peer that can stop replying at an exact startup phase."""

    def __init__(self, name: str, stall: str | None, closed: list[str]) -> None:
        super().__init__(f"conn-{name}")
        self.name = name
        self.stall = stall
        self.closed = closed
        self.replies: asyncio.Queue[bytes] = asyncio.Queue()
        self.reached = asyncio.Event()
        self.methods: list[str] = []
        self.close_count = 0
        self.eof_count = 0

    async def receive(self) -> bytes:
        return await self.replies.get()

    async def send(self, data: bytes) -> None:
        request = json.loads(data)
        method = request["method"]
        self.methods.append(method)
        phase = {"initialize": "initialize", "tools/list": "discovery"}.get(method)
        if phase == self.stall:
            self.reached.set()
            return
        if "id" not in request:
            return
        if method == "initialize":
            result = {
                "protocolVersion": "2024-11-05",
                "capabilities": {"tools": {}},
                "serverInfo": {"name": self.name, "version": "1"},
            }
        else:
            assert method == "tools/list"
            result = {"tools": [{"name": "echo", "inputSchema": {"type": "object"}}]}
        await self.replies.put(
            json.dumps(
                {"jsonrpc": "2.0", "id": request["id"], "result": result}
            ).encode()
            + b"\n"
        )

    async def send_eof(self) -> None:
        await anyio.lowlevel.checkpoint()
        self.eof_count += 1

    async def aclose(self) -> None:
        await anyio.lowlevel.checkpoint()
        self.close_count += 1
        self.closed.append(self.name)


class ScriptedAccessor(FakeAccessor):
    def __init__(self, stalls: dict[str, str | None]) -> None:
        super().__init__("workspace")
        self.closed: list[str] = []
        self.peers = {
            name: ScriptedProcess(name, stall, self.closed)
            for name, stall in stalls.items()
        }

    @override
    async def desktop_action(
        self,
        action: str,
        args: dict[str, Any] | None = None,
        timeout: float | None = None,
    ) -> dict[str, Any]:
        """Supply the workspace binding required by an engine execution accessor."""
        assert action == "binding"
        return {"ok": True, "display": ":99", "xauthority": "/run/test.xauth"}

    @override
    async def read_file(self, path: str, max_size: int | None = None) -> FileContent:
        """Serve no workspace files (prompt context walks find none)."""
        raise FileNotFoundError(path)

    @override
    async def open_process(self, launch: ProcessStreamLaunch) -> ScriptedProcess:
        process = self.peers[launch.command[0]]
        if process.stall == "transport":
            process.reached.set()
            await anyio.sleep_forever()
        return process


def prepared_servers(*names: str) -> PreparedPluginRuntime:
    plugin = EffectivePluginSnapshot(
        id=uuid.uuid4(),
        name="Plug",
        slug="plug",
        description="",
        organization_id=None,
        is_global=True,
        mcp_servers=tuple(
            PluginMcpServerSnapshot(
                id=uuid.uuid4(),
                name=name,
                slug=name,
                transport="stdio",
                command=name,
                startup_timeout_seconds=1 if name == "bad" else 5,
                request_timeout_seconds=10,
            )
            for name in names
        ),
    )
    return PreparedPluginRuntime(
        snapshot=WorkspacePluginSnapshot(
            workspace_id=uuid.uuid4(), organization_id=uuid.uuid4(), plugins=(plugin,)
        ),
        plaintexts={plugin.id: {}},
    )


class FailingRelayAccessor(ScriptedAccessor):
    """Stdio peers work; every workspace TCP relay open fails.

    The failure surfaces inside the SDK's per-request task, which cancels
    the host task through the SDK task group, as for a production POST.
    """

    def __init__(self, stalls: dict[str, str | None], *, hold: bool = False):
        super().__init__(stalls)
        self.hold = hold
        self.tcp_reached = asyncio.Event()
        self.release = asyncio.Event()

    @override
    async def open_tcp(
        self,
        host: str,
        port: int,
        *,
        tls: bool = False,
        server_hostname: str | None = None,
        timeout: float | None = None,
    ) -> WorkspaceByteStream:
        self.tcp_reached.set()
        if self.hold:
            await self.release.wait()
        raise OSError("workspace relay refused")


def http_connection(name: str = "web") -> McpServerConnection:
    conn = stdio_connection(name, 5)
    conn.transport = "streamable_http"
    conn.url = "http://localhost:8123/mcp"
    return conn


def prepared_with_http(*stdio: str, http: str = "web") -> PreparedPluginRuntime:
    prepared = prepared_servers(*stdio)
    plugin = prepared.snapshot.plugins[0]
    server = PluginMcpServerSnapshot(
        id=uuid.uuid4(),
        name=http,
        slug=http,
        transport="streamable_http",
        command="",
        url="http://localhost:8123/mcp",
        startup_timeout_seconds=5,
        request_timeout_seconds=10,
    )
    plugin = EffectivePluginSnapshot(
        id=plugin.id,
        name=plugin.name,
        slug=plugin.slug,
        description="",
        organization_id=None,
        is_global=True,
        mcp_servers=(server, *plugin.mcp_servers),
    )
    return PreparedPluginRuntime(
        snapshot=WorkspacePluginSnapshot(
            workspace_id=prepared.snapshot.workspace_id,
            organization_id=prepared.snapshot.organization_id,
            plugins=(plugin,),
        ),
        plaintexts={plugin.id: {}},
    )


class FakeByteStream(ByteStreamDouble):
    """In-memory TCP byte stream double."""

    def __init__(self, script: list[bytes]) -> None:
        super().__init__()
        self._script = list(script)
        self.sent = bytearray()
        self.eof_sent = False
        self.closed = False

    async def receive(self) -> bytes:
        if self._script:
            await asyncio.sleep(0.005)
            return self._script.pop(0)
        await asyncio.sleep(3600)
        return b""

    async def send(self, data: bytes) -> None:
        self.sent.extend(bytes(data))

    async def send_eof(self) -> None:
        self.eof_sent = True

    async def aclose(self) -> None:
        self.closed = True


def stdio_connection(name: str, timeout: float) -> McpServerConnection:
    return McpServerConnection(
        plugin_id=uuid.uuid4(),
        plugin_slug="plug",
        plugin_name="Plug",
        server_id=uuid.uuid4(),
        server_slug=name,
        server_name=name,
        transport="stdio",
        command=[name],
        cwd="/workspace",
        startup_timeout_seconds=timeout,
        request_timeout_seconds=10,
    )


@dataclass
class StubToolConnection:
    """``McpToolConnection`` double: no approvals; calls fail unless scripted."""

    plugin_slug: str = "plug"
    server_slug: str = "srv"
    tool_policy: dict[str, object] = field(default_factory=dict[str, object])
    calls: list[tuple[str, dict[str, Any]]] = field(
        default_factory=list[tuple[str, dict[str, Any]]]
    )

    async def approval(self, tool: str, arguments: dict[str, Any]) -> Approval | None:
        return None

    async def call_tool(self, original_name: str, args: dict[str, Any]) -> ToolResult:
        self.calls.append((original_name, dict(args)))
        raise ToolError("stub connection", tool=original_name)


def mcp_tool(
    namespaced: str,
    original: str = "echo",
    connection: McpToolConnection | None = None,
    *,
    schema: dict[str, Any] | None = None,
) -> McpTool:
    """Return an MCP tool proxying *original* through *connection*."""
    return McpTool(
        DiscoveredMcpTool(
            name=original,
            namespaced_name=namespaced,
            description="echo it",
            input_schema=schema or {"type": "object"},
            title=f"P / S / {original}",
        ),
        connection if connection is not None else StubToolConnection(),
    )
