"""The Codex app-server process and its managed MCP relays under one lease."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from typing import Any

from apps.harness.access.base import WorkspaceAccessor
from apps.harness.computer_use.desktop_leases import DesktopLease

from .auth import CodexAuthConfiguration
from .mcp_bridge import ManagedMcpBridge
from .protocol import CodexProtocol
from .tools import CodexToolPlan

ServerRequest = Callable[[str, dict[str, Any]], Awaitable[dict[str, Any]]]


class CodexAppServer:
    """Start, handshake and close one app-server process owned by *lease*."""

    def __init__(
        self,
        accessor: WorkspaceAccessor,
        lease: DesktopLease,
        server_request: ServerRequest,
    ) -> None:
        self.accessor = accessor
        self.lease = lease
        self.server_request = server_request
        self.stream: Any = None
        self.rpc: CodexProtocol | None = None
        self.bridges: list[ManagedMcpBridge] = []

    async def start_relays(
        self,
        plan: CodexToolPlan,
        invoke: Callable[[dict[str, Any]], Awaitable[dict[str, Any]]],
        cwd: str,
        settings: dict[str, Any],
    ) -> None:
        """Start one relay per native MCP server and add it to *settings*."""
        for server, server_schemas in plan.native_groups.items():
            bridge = ManagedMcpBridge(
                server_schemas, invoke, names=plan.native_names[server]
            )
            self.bridges.append(bridge)
            settings[f"mcp_servers.{server}"] = await bridge.start(
                self.accessor, cwd, self.lease.owner
            )

    async def launch(
        self,
        argv: list[str],
        cwd: str,
        env: dict[str, str],
        auth: CodexAuthConfiguration,
    ) -> CodexProtocol:
        """Open the process, initialize the protocol and log in a ChatGPT account."""
        self.stream = await asyncio.wait_for(
            self.accessor.open_process(
                argv, cwd, env, owner=self.lease.owner, timeout=45
            ),
            45,
        )
        rpc = self.rpc = CodexProtocol(self.stream, self.server_request)
        await rpc.request(
            "initialize",
            {
                "clientInfo": {"name": "opencuria", "version": "1"},
                "capabilities": {"experimentalApi": True},
            },
        )
        await rpc.send({"method": "initialized"})
        if auth.provider_id == "chatgpt":
            login = await rpc.request(
                "account/login/start", auth.login_data, timeout=10
            )
            if login.get("type") != "chatgptAuthTokens":
                raise RuntimeError("Codex rejected external ChatGPT authorization")
        return rpc

    async def close(self) -> Exception | None:
        """Close the protocol (or bare process) and relays; return the first error.

        The lease release afterwards confirms that every process is dead, even
        when closing a stream failed.
        """
        error: Exception | None = None
        try:
            if self.rpc:
                await self.rpc.close()
            elif self.stream:
                await asyncio.wait_for(self.stream.aclose(), 15)
        except Exception as exc:
            error = exc
        for bridge in reversed(self.bridges):
            try:
                await bridge.close()
            except Exception as exc:
                error = error or exc
        return error
