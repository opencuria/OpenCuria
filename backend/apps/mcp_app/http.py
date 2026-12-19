"""The public MCP endpoint (Streamable HTTP) at ``/api/v1/mcp``.

Clients outside OpenCuria (Claude, Claude Code, Cursor) call it with an
OAuth access token of this installation or an API key with the ``mcp``
permission (``Authorization: Bearer …`` or ``X-API-Key: …``). Everything is
checked here, before the MCP SDK sees the request:

- the ``Host`` header against ``ALLOWED_HOSTS`` and, when a browser sends
  one, the ``Origin`` against this installation's origins (DNS rebinding);
- the credential: without a valid one the answer is ``401`` with a
  ``WWW-Authenticate`` challenge pointing at the protected resource metadata,
  which starts the OAuth sign-in in Claude;
- a rate limit per user.

The authenticated :class:`Principal` travels in the ASGI scope (ContextVars
would not reach the server tasks). The server is stateless and answers with
JSON, so any backend process serves any request and long calls (``chat_read``
waits up to 120 seconds) simply hold the response open.
"""

from __future__ import annotations

import json
import time
from collections.abc import AsyncGenerator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

import structlog
from asgiref.sync import sync_to_async
from asgiref.typing import ASGIReceiveCallable, ASGISendCallable, HTTPScope, Scope
from django.conf import settings
from django.core.cache import cache
from django.http.request import split_domain_port, validate_host
from mcp.server.streamable_http_manager import StreamableHTTPSessionManager

from apps.accounts.models import APIKeyPermission, User
from apps.accounts.services.api_keys import API_KEY_MARKER, APIKeyService
from apps.oauth_server import endpoints
from apps.oauth_server.services.tokens import TokenService
from apps.organizations.services.organizations import OrganizationService

from .context import OrganizationRole, Principal
from .public import PRINCIPAL_SCOPE_KEY, create_public_server

log = structlog.get_logger(__name__)

#: The endpoint's paths (a trailing slash is tolerated).
MCP_PATHS = frozenset({endpoints.MCP_PATH, f"{endpoints.MCP_PATH}/"})
#: Requests per user and minute, across all backend processes (the cache).
RATE_LIMIT = 300
RATE_WINDOW_SECONDS = 60


@dataclass(frozen=True)
class Refusal:
    """An HTTP error answered before the MCP server runs."""

    status: int
    error: str
    description: str
    #: Whether a ``WWW-Authenticate`` challenge starts a sign-in.
    challenge: bool = False


def _header(scope: HTTPScope, name: bytes) -> str | None:
    """Return the first value of header *name* (lowercase) in *scope*."""
    for key, value in scope["headers"]:
        if key.lower() == name:
            return value.decode("latin-1")
    return None


def _origin(url: str) -> str:
    """Return the ``scheme://host[:port]`` of *url*, lowercased."""
    parts = urlsplit(url.strip())
    return f"{parts.scheme}://{parts.netloc}".lower()


def origin_allowed(origin: str) -> bool:
    """Whether a browser on *origin* may call the endpoint.

    That is this installation's own web app (``PUBLIC_URL`` and the trusted
    CSRF origins); other sites could otherwise reach a local instance through
    DNS rebinding.
    """
    trusted = {_origin(str(settings.PUBLIC_URL))}
    trusted.update(_origin(str(item)) for item in settings.CSRF_TRUSTED_ORIGINS)
    return _origin(origin) in trusted


def host_allowed(host: str | None) -> bool:
    """Whether the ``Host`` header names this installation (``ALLOWED_HOSTS``)."""
    if not host:
        return False
    domain, _port = split_domain_port(host)
    return bool(domain) and validate_host(domain, settings.ALLOWED_HOSTS)


def _organizations(user: User) -> tuple[OrganizationRole, ...]:
    return tuple(
        OrganizationRole(
            organization_id=organization["id"],
            name=organization["name"],
            slug=organization["slug"],
            role=organization["role"],
        )
        for organization in OrganizationService().list_user_organizations(user)
    )


def authenticate(authorization: str | None, api_key: str | None) -> Principal | Refusal:
    """Return the caller a request's credential names, or why it is refused.

    API keys need the ``mcp`` permission; other bearer tokens must be access
    tokens of this installation's authorization server.
    """
    scheme, _, token = (authorization or "").partition(" ")
    token = token.strip()
    if api_key is None and not (scheme.lower() == "bearer" and token):
        return Refusal(401, "invalid_token", "Sign in to use OpenCuria", challenge=True)
    if api_key is not None or token.startswith(API_KEY_MARKER):
        key = APIKeyService().authenticate(api_key if api_key is not None else token)
        if key is None:
            return Refusal(
                401,
                "invalid_token",
                "The API key is invalid or expired",
                challenge=True,
            )
        if not key.has_permission(APIKeyPermission.MCP):
            return Refusal(
                403, "insufficient_scope", "The API key lacks the 'mcp' permission"
            )
        user, credential = key.user, f"api_key:{key.id}"
    else:
        grant = TokenService().authenticate(token)
        if grant is None:
            return Refusal(
                401,
                "invalid_token",
                "The access token is invalid, expired or revoked",
                challenge=True,
            )
        user, credential = grant.user, f"oauth_grant:{grant.grant_id}"
    return Principal(
        user=user, organizations=_organizations(user), credential=credential
    )


def within_rate(user_id: int, window: int) -> bool:
    """Count one request of the user in *window*; False once over the limit."""
    key = f"mcp:public-rate:{user_id}:{window}"
    cache.add(key, 0, RATE_WINDOW_SECONDS * 2)
    try:
        count = cache.incr(key)
    except ValueError:
        cache.set(key, 1, RATE_WINDOW_SECONDS * 2)
        count = 1
    return count <= RATE_LIMIT


async def _answer(send: ASGISendCallable, refusal: Refusal) -> None:
    """Send *refusal* as a JSON error response."""
    headers: list[tuple[bytes, bytes]] = [
        (b"content-type", b"application/json"),
        (b"cache-control", b"no-store"),
    ]
    if refusal.challenge:
        challenge = (
            f'Bearer error="{refusal.error}", '
            f'error_description="{refusal.description}", '
            f'resource_metadata="{endpoints.resource_metadata_url()}", '
            f'scope="{endpoints.MCP_SCOPE}"'
        )
        headers.append((b"www-authenticate", challenge.encode("latin-1")))
    if refusal.status == 429:
        headers.append((b"retry-after", str(RATE_WINDOW_SECONDS).encode()))
    body = json.dumps(
        {"error": refusal.error, "error_description": refusal.description}
    ).encode()
    await send(
        {
            "type": "http.response.start",
            "status": refusal.status,
            "headers": headers,
            "trailers": False,
        }
    )
    await send({"type": "http.response.body", "body": body, "more_body": False})


class PublicMcpEndpoint:
    """ASGI app of the public MCP endpoint; serves while :meth:`running`."""

    def __init__(self) -> None:
        self.server = create_public_server()
        # The SDK's ASGI handler while running (the SDK types ASGI with
        # Starlette's aliases, this module with asgiref's TypedDicts).
        self._handle: Callable[..., Awaitable[None]] | None = None

    @asynccontextmanager
    async def running(self) -> AsyncGenerator[None]:
        """Serve requests for the lifetime of the block (the ASGI lifespan)."""
        manager = StreamableHTTPSessionManager(
            app=self.server, stateless=True, json_response=True
        )
        async with manager.run():
            self._handle = manager.handle_request
            try:
                yield
            finally:
                self._handle = None

    async def _check(self, scope: HTTPScope) -> Principal | Refusal:
        """Check host, origin, credential and rate of a request."""
        if not host_allowed(_header(scope, b"host")):
            return Refusal(400, "invalid_request", "Unknown host")
        origin = _header(scope, b"origin")
        if origin is not None and not origin_allowed(origin):
            return Refusal(403, "invalid_request", "Origin not allowed")
        found = await sync_to_async(authenticate)(
            _header(scope, b"authorization"), _header(scope, b"x-api-key")
        )
        if isinstance(found, Refusal):
            return found
        window = int(time.time()) // RATE_WINDOW_SECONDS
        if not await sync_to_async(within_rate)(found.user.id, window):
            return Refusal(429, "rate_limited", "Too many requests; retry in a minute")
        return found

    async def __call__(
        self, scope: Scope, receive: ASGIReceiveCallable, send: ASGISendCallable
    ) -> None:
        """Authenticate the request and hand it to the MCP server."""
        if scope["type"] != "http":
            # Streamable HTTP has no WebSockets: refuse the handshake.
            await send({"type": "websocket.close", "code": 1008, "reason": ""})
            return
        handle = self._handle
        if handle is None:
            await _answer(
                send, Refusal(503, "unavailable", "The MCP server is not running")
            )
            return
        found = await self._check(scope)
        if isinstance(found, Refusal):
            log.info(
                "mcp_public_request_refused",
                status=found.status,
                error=found.error,
                path=scope["path"],
            )
            await _answer(send, found)
            return
        served: dict[str, Any] = {**scope, PRINCIPAL_SCOPE_KEY: found}
        await handle(served, receive, send)
