"""Open the stdio, HTTP and built-in transports of an MCP server connection."""

from __future__ import annotations

from collections.abc import Callable
from contextlib import AsyncExitStack
from typing import Any

import httpx

from apps.harness.access.process_launch import ProcessStreamLaunch

from .builtin import open_builtin_server
from .discovery import McpServerHealthError
from .public_http import (
    PublicEndpointError,
    build_public_http_client,
    resolve_public_origin,
)
from .stdio import workspace_stdio_client
from .workspace_http import build_workspace_http_client, parse_mcp_http_url


class McpTransports:
    """Transport opening of :class:`~.connection.McpServerConnection`."""

    async def _open_transport(self, stack: AsyncExitStack, accessor: Any) -> None:
        """Open the workspace-local transport into ``(read, write)``."""
        transport = (self.transport or "").strip().lower()
        if transport == "stdio":
            if not self.command:
                raise McpServerHealthError(
                    f"MCP server {self.desc} has no stdio command"
                )
            ctx = workspace_stdio_client(
                accessor,
                ProcessStreamLaunch(
                    list(self.command),
                    self.cwd,
                    dict(self.env),
                    timeout=float(self.startup_timeout_seconds or 30.0),
                    owner=(
                        self.desktop_lease.owner
                        if self.desktop_lease is not None
                        else None
                    ),
                ),
                server_desc=self.desc,
            )
            read, write = await stack.enter_async_context(ctx)
            self._read, self._write = read, write
        elif transport in ("streamable_http", "sse"):
            await self._open_http_transport(stack, accessor, transport)
        elif transport == "builtin":
            # OpenCuria's own management server, served in this process for
            # the workspace owner: no network hop, no credentials.
            server = await stack.enter_async_context(
                open_builtin_server(
                    self.workspace_id,
                    self.organization_id,
                    session_id=str(self.run_context.get("session_id") or ""),
                    mode=str(self.run_context.get("mode") or ""),
                )
            )
            self._read, self._write = server.streams
            self._approval_check = server.approval_reason
        else:
            raise McpServerHealthError(
                f"MCP server {self.desc} has unsupported transport '{self.transport}'"
            )

    async def _http_client_factory(
        self, accessor: Any
    ) -> Callable[[dict[str, str], httpx.Timeout], httpx.AsyncClient]:
        """Return the client builder for where this server's requests leave.

        A server bound to an OAuth credential is reached from the backend over
        pinned public HTTPS, and its bearer token never enters the workspace.
        Every other HTTP server is reached from inside the workspace, which
        may host it on its own localhost or network.
        """
        if self.oauth_credential_id is None:

            def workspace_client(
                headers: dict[str, str], timeout: httpx.Timeout
            ) -> httpx.AsyncClient:
                client, _ = build_workspace_http_client(
                    accessor,
                    self.url,
                    headers=headers,
                    timeout=timeout,
                    follow_redirects=False,
                )
                return client

            return workspace_client
        try:
            origin = await resolve_public_origin(self.url)
        except PublicEndpointError as exc:
            raise McpServerHealthError(
                f"MCP server {self.desc} is not a public HTTPS endpoint: {exc}"
            ) from None

        from apps.credentials.oauth.tokens import McpOAuthHTTPAuth

        def oauth_client(
            headers: dict[str, str], timeout: httpx.Timeout
        ) -> httpx.AsyncClient:
            if any(key.lower() == "authorization" for key in headers):
                raise McpServerHealthError(
                    "OAuth Authorization header cannot be overridden"
                )
            client = build_public_http_client(origin, headers=headers, timeout=timeout)
            client.auth = McpOAuthHTTPAuth(
                self.oauth_credential_id, self.oauth_service_id, self.url
            )
            return client

        return oauth_client

    async def _open_http_transport(
        self, stack: AsyncExitStack, accessor: Any, transport: str
    ) -> None:
        """Open an MCP HTTP client (see :meth:`_http_client_factory`).

        Each transport owns its client lifecycle: ``streamable_http``
        uses one entered client passed explicitly; ``sse`` builds its
        own per-call clients through a factory that opens a fresh
        client per SDK call (never a shared, already entered client),
        so closing stays idempotent per transport. OAuth clients always
        carry their own auth; the SDK cannot replace it.
        """
        _, _, _, _ = parse_mcp_http_url(self.url)
        timeout = httpx.Timeout(30.0, read=float(self.request_timeout_seconds or 60.0))
        new_client = await self._http_client_factory(accessor)
        if transport == "streamable_http":
            from mcp.client.streamable_http import streamable_http_client

            client = new_client(dict(self.headers or {}), timeout)
            await stack.enter_async_context(client)
            ctx = streamable_http_client(self.url, http_client=client)
            read, write, _session_id_cb = await stack.enter_async_context(ctx)
        else:
            from mcp.client.sse import sse_client

            def _factory(
                headers: dict[str, str] | None = None,
                timeout: httpx.Timeout | None = None,
                auth: Any | None = None,
            ) -> httpx.AsyncClient:
                # Fresh client per SDK call: the SDK enters/closes it itself
                # (async-with in sse_client), so no shared entered client is
                # reused here. ``auth`` is the None passed to sse_client below.
                del auth
                merged = dict(self.headers or {})
                if headers:
                    merged.update(headers)
                return new_client(merged, timeout or httpx.Timeout(30.0, read=300.0))

            ctx = sse_client(
                self.url,
                headers=dict(self.headers or {}),
                httpx_client_factory=_factory,
            )
            read, write = await stack.enter_async_context(ctx)
        self._read, self._write = read, write
