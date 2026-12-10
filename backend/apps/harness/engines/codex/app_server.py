"""The Codex app-server process and its managed MCP relays under one lease."""

from __future__ import annotations

import asyncio
from typing import Any

import structlog

from apps.harness.access.base import WorkspaceAccessor
from apps.harness.access.process_launch import ProcessStreamLaunch
from apps.harness.computer_use.desktop_leases import DesktopLease

from .auth import CodexAuthConfiguration
from .mcp_bridge import ManagedInvoke, ManagedMcpBridge
from .protocol import CodexProtocol, CodexStream, ServerRequestHandler
from .tools import CodexToolPlan

log = structlog.get_logger(__name__)


class CodexAppServer:
    """Start, handshake and close one app-server process owned by *lease*."""

    def __init__(
        self,
        accessor: WorkspaceAccessor,
        lease: DesktopLease,
        server_request: ServerRequestHandler,
    ) -> None:
        self.accessor = accessor
        self.lease = lease
        self.server_request = server_request
        self.stream: CodexStream | None = None
        self.rpc: CodexProtocol | None = None
        self.bridges: list[ManagedMcpBridge] = []

    async def start_relays(
        self, plan: CodexToolPlan, invoke: ManagedInvoke, cwd: str
    ) -> dict[str, dict[str, Any]]:
        """Start one relay per native MCP server; return their Codex settings."""
        settings: dict[str, dict[str, Any]] = {}
        for server, server_schemas in plan.native_groups.items():
            bridge = ManagedMcpBridge(
                server_schemas, invoke, names=plan.native_names[server]
            )
            self.bridges.append(bridge)
            settings[f"mcp_servers.{server}"] = await bridge.start(
                self.accessor, cwd, self.lease.owner
            )
        return settings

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
                ProcessStreamLaunch(argv, cwd, env, owner=self.lease.owner, timeout=45)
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
            login = await rpc.request("account/login/start", auth.login_data)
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
            # Teardown boundary: the relays still close; the caller decides.
            log.warning("codex_process_close_failed", exc_info=True, secret_safe=True)
            error = exc
        for bridge in reversed(self.bridges):
            try:
                await bridge.close()
            except Exception as exc:
                log.warning("codex_relay_close_failed", exc_info=True, secret_safe=True)
                error = error or exc
        return error
