"""Open the stdio, HTTP and built-in transports of an MCP server connection."""

from __future__ import annotations

import uuid
from collections.abc import Awaitable, Callable
from contextlib import AsyncExitStack
from dataclasses import dataclass, field

import httpx
from mcp.client import sse as mcp_sse
from mcp.client.streamable_http import streamable_http_client

from apps.credentials.oauth.tokens import McpOAuthHTTPAuth
from apps.harness.access.base import WorkspaceAccessor
from apps.harness.access.process_launch import ProcessStreamLaunch

from .builtin import ApprovalCheck, open_builtin_server
from .discovery import McpServerHealthError
from .public_http import (
    PublicEndpointError,
    oauth_client_factory,
    resolve_public_origin,
)
from .stdio import workspace_stdio_client
from .streams import SessionStreams
from .workspace_http import (
    HttpClientFactory,
    parse_mcp_http_url,
    per_call_client_factory,
    workspace_client_factory,
)


@dataclass(frozen=True)
class OAuthBinding:
    """The OAuth credential an HTTP server's requests carry."""

    credential_id: uuid.UUID
    service_id: uuid.UUID | None


@dataclass(frozen=True)
class BuiltinScope:
    """The run the built-in server serves (workspace owner, chat, mode)."""

    workspace_id: uuid.UUID
    organization_id: uuid.UUID
    session_id: str
    mode: str


@dataclass(frozen=True)
class TransportTarget:
    """Where and how one server's transport opens; secrets are ``repr=False``."""

    desc: str
    kind: str
    command: list[str]
    cwd: str
    url: str = ""
    env: dict[str, str] = field(default_factory=dict[str, str], repr=False)
    headers: dict[str, str] = field(default_factory=dict[str, str], repr=False)
    oauth: OAuthBinding | None = field(default=None, repr=False)
    startup_timeout: float = 30.0
    request_timeout: float = 60.0
    #: The desktop lease that owns a stdio process (managed stream).
    owner: dict[str, str] | None = None
    builtin: BuiltinScope | None = None


@dataclass(frozen=True)
class OpenedTransport:
    """The session streams of an opened transport and its approval policy."""

    streams: SessionStreams
    #: Only the built-in server declares approvals.
    approval_check: ApprovalCheck | None = None


_Opener = Callable[
    [AsyncExitStack, WorkspaceAccessor, TransportTarget], Awaitable[OpenedTransport]
]


async def _open_stdio(
    stack: AsyncExitStack, accessor: WorkspaceAccessor, target: TransportTarget
) -> OpenedTransport:
    if not target.command:
        raise McpServerHealthError(f"MCP server {target.desc} has no stdio command")
    launch = ProcessStreamLaunch(
        list(target.command),
        target.cwd,
        dict(target.env),
        timeout=target.startup_timeout,
        owner=target.owner,
    )
    streams = await stack.enter_async_context(
        workspace_stdio_client(accessor, launch, server_desc=target.desc)
    )
    return OpenedTransport(streams)


async def _open_builtin(
    stack: AsyncExitStack, target: TransportTarget
) -> OpenedTransport:
    """Serve OpenCuria's own management server in this process.

    It runs for the workspace owner: no network hop, no credentials.
    """
    scope = target.builtin
    if scope is None:
        raise McpServerHealthError(
            f"MCP server {target.desc} has no workspace for the built-in server"
        )
    try:
        server = await stack.enter_async_context(
            open_builtin_server(
                scope.workspace_id,
                scope.organization_id,
                session_id=scope.session_id,
                mode=scope.mode,
            )
        )
    except Exception as exc:
        # Plugin-point boundary: the registered server fails with its own
        # errors (no context for the workspace, database); it is skipped.
        raise McpServerHealthError(
            f"MCP server {target.desc} could not start ({type(exc).__name__})"
        ) from exc
    return OpenedTransport(server.streams, server.approval_reason)


async def _client_factory(
    accessor: WorkspaceAccessor, target: TransportTarget
) -> HttpClientFactory:
    """Return the client builder for where this server's requests leave.

    A server bound to an OAuth credential is reached from the backend over
    pinned public HTTPS, and its bearer token never enters the workspace.
    Every other HTTP server is reached from inside the workspace, which
    may host it on its own localhost or network.
    """
    if target.oauth is None:
        return workspace_client_factory(accessor, target.url)
    try:
        origin = await resolve_public_origin(target.url)
    except PublicEndpointError as exc:
        raise McpServerHealthError(
            f"MCP server {target.desc} is not a public HTTPS endpoint: {exc}"
        ) from None
    service_id = target.oauth.service_id
    if service_id is None:
        # Fail closed: without its service the token cannot be resolved, and
        # the server must not fall back to the workspace relay.
        raise McpServerHealthError(
            f"MCP server {target.desc} has no OAuth service configured"
        )
    auth = McpOAuthHTTPAuth(target.oauth.credential_id, service_id, target.url)
    return oauth_client_factory(origin, auth)


async def _open_streamable_http(
    stack: AsyncExitStack, accessor: WorkspaceAccessor, target: TransportTarget
) -> OpenedTransport:
    """Open streamable HTTP over one entered client passed to the SDK."""
    parse_mcp_http_url(target.url)
    new_client = await _client_factory(accessor, target)
    client = new_client(dict(target.headers), _http_timeout(target))
    await stack.enter_async_context(client)
    read, write, _session_id = await stack.enter_async_context(
        streamable_http_client(target.url, http_client=client)
    )
    return OpenedTransport((read, write))


async def _open_sse(
    stack: AsyncExitStack, accessor: WorkspaceAccessor, target: TransportTarget
) -> OpenedTransport:
    """Open SSE; the SDK builds (and closes) a fresh client per call.

    Closing stays idempotent per transport: no shared, already entered
    client is reused. OAuth clients always carry their own auth; the SDK
    cannot replace it.
    """
    parse_mcp_http_url(target.url)
    new_client = await _client_factory(accessor, target)
    streams = await stack.enter_async_context(
        mcp_sse.sse_client(
            target.url,
            headers=dict(target.headers),
            httpx_client_factory=per_call_client_factory(
                new_client, dict(target.headers)
            ),
        )
    )
    return OpenedTransport(streams)


def _http_timeout(target: TransportTarget) -> httpx.Timeout:
    return httpx.Timeout(30.0, read=target.request_timeout)


_OPENERS: dict[str, _Opener] = {
    "stdio": _open_stdio,
    "streamable_http": _open_streamable_http,
    "sse": _open_sse,
}


async def open_transport(
    stack: AsyncExitStack, accessor: WorkspaceAccessor, target: TransportTarget
) -> OpenedTransport:
    """Open *target*'s transport into *stack* (closed with it, LIFO)."""
    if target.kind == "builtin":
        return await _open_builtin(stack, target)
    opener = _OPENERS.get(target.kind)
    if opener is None:
        raise McpServerHealthError(
            f"MCP server {target.desc} has unsupported transport '{target.kind}'"
        )
    return await opener(stack, accessor, target)
