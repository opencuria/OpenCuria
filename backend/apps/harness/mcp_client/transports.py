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
    """The run the built-in server serves (workspace, its user, chat, mode)."""

    workspace_id: uuid.UUID
    organization_id: uuid.UUID
    session_id: str
    mode: str
    #: The member who started the run; empty acts for the workspace owner.
    user_id: str = ""


@dataclass(frozen=True)
class HttpEndpoint:
    """An HTTP server's URL, rendered headers and OAuth credential."""

    url: str
    headers: dict[str, str] = field(default_factory=dict[str, str], repr=False)
    oauth: OAuthBinding | None = field(default=None, repr=False)
    #: Read timeout of one request (the SDK's long-poll stream included).
    request_timeout: float = 60.0


@dataclass(frozen=True)
class TransportTarget:
    """Where and how one server's transport opens; secrets are ``repr=False``.

    *kind* selects the part that is used: the stdio process launch (with
    the rendered env), the HTTP endpoint or the built-in server's run.
    """

    desc: str
    kind: str
    stdio: ProcessStreamLaunch | None = field(default=None, repr=False)
    http: HttpEndpoint | None = None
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
    launch = target.stdio
    if launch is None or not launch.command:
        raise McpServerHealthError(f"MCP server {target.desc} has no stdio command")
    streams = await stack.enter_async_context(
        workspace_stdio_client(accessor, launch, server_desc=target.desc)
    )
    return OpenedTransport(streams)


async def _open_builtin(
    stack: AsyncExitStack, target: TransportTarget
) -> OpenedTransport:
    """Serve OpenCuria's own management server in this process.

    It runs for the member who started the run: no network hop, no
    credentials.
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
                user_id=scope.user_id,
            )
        )
    except Exception as exc:
        # Plugin-point boundary: the registered server fails with its own
        # errors (no context for the workspace, database); it is skipped.
        raise McpServerHealthError(
            f"MCP server {target.desc} could not start ({type(exc).__name__})"
        ) from exc
    return OpenedTransport(server.streams, server.approval_reason)


def _endpoint(target: TransportTarget) -> HttpEndpoint:
    """Return the target's checked HTTP endpoint."""
    if target.http is None:
        raise McpServerHealthError(f"MCP server {target.desc} has no URL")
    parse_mcp_http_url(target.http.url)
    return target.http


async def _client_factory(
    accessor: WorkspaceAccessor, desc: str, endpoint: HttpEndpoint
) -> HttpClientFactory:
    """Return the client builder for where this server's requests leave.

    A server bound to an OAuth credential is reached from the backend over
    pinned public HTTPS, and its bearer token never enters the workspace.
    Every other HTTP server is reached from inside the workspace, which
    may host it on its own localhost or network.
    """
    if endpoint.oauth is None:
        return workspace_client_factory(accessor, endpoint.url)
    try:
        origin = await resolve_public_origin(endpoint.url)
    except PublicEndpointError as exc:
        raise McpServerHealthError(
            f"MCP server {desc} is not a public HTTPS endpoint: {exc}"
        ) from None
    service_id = endpoint.oauth.service_id
    if service_id is None:
        # Fail closed: without its service the token cannot be resolved, and
        # the server must not fall back to the workspace relay.
        raise McpServerHealthError(f"MCP server {desc} has no OAuth service configured")
    auth = McpOAuthHTTPAuth(endpoint.oauth.credential_id, service_id, endpoint.url)
    return oauth_client_factory(origin, auth)


async def _open_streamable_http(
    stack: AsyncExitStack, accessor: WorkspaceAccessor, target: TransportTarget
) -> OpenedTransport:
    """Open streamable HTTP over one entered client passed to the SDK."""
    endpoint = _endpoint(target)
    new_client = await _client_factory(accessor, target.desc, endpoint)
    client = new_client(
        dict(endpoint.headers), httpx.Timeout(30.0, read=endpoint.request_timeout)
    )
    await stack.enter_async_context(client)
    read, write, _session_id = await stack.enter_async_context(
        streamable_http_client(endpoint.url, http_client=client)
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
    endpoint = _endpoint(target)
    new_client = await _client_factory(accessor, target.desc, endpoint)
    streams = await stack.enter_async_context(
        mcp_sse.sse_client(
            endpoint.url,
            headers=dict(endpoint.headers),
            httpx_client_factory=per_call_client_factory(
                new_client, dict(endpoint.headers)
            ),
        )
    )
    return OpenedTransport(streams)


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
