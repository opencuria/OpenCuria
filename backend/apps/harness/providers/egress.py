"""The harness's one owner of egress HTTP clients (TID251 owner).

Harness code that reaches a public host gets its client here: the provider
adapters through the factories below, other harness code such as the
``webfetch`` tool through :func:`pinned_client` (a pinned, redirect-free
client for already checked addresses; nothing provider-specific). The only
other client builders in the harness are the MCP transports in
``mcp_client`` (their own owners: OAuth-bound public servers and the
workspace network).

OpenRouter and OpenAI-compatible accounts carry a ``base_url`` that members
choose, so the backend reaches it like any untrusted URL: http(s) only,
public addresses only (resolved once and pinned against DNS rebinding), no
redirects, no proxies from the environment and bounded response bodies and
SSE lines. Operators allow self-hosted model servers on private networks by
host name (``settings.PROVIDER_PRIVATE_HOSTS``); callers pass that allowlist
in, so wire adapters stay free of Django.

ChatGPT and its OAuth issuer are fixed vendor hosts, not member input; they
are reached through :func:`public_client`.

Every factory yields an injected client unchanged instead (tests pass clients
with mock transports).
"""

from __future__ import annotations

import asyncio
import ipaddress
import socket
from collections.abc import AsyncGenerator, Collection, Generator
from contextlib import asynccontextmanager, contextmanager
from dataclasses import dataclass
from typing import TYPE_CHECKING, TypeAlias
from urllib.parse import urlsplit

import httpx

from common.public_egress import (
    EgressError,
    async_pinned_transport,
    is_public_address,
    pinned_transport,
    resolve_public_addresses,
)

from .base import ProviderResponseError

#: Largest non-streaming completion or transcription body.
MAX_RESPONSE_BYTES = 16 * 1024 * 1024
#: Largest model catalog body.
MAX_CATALOG_BYTES = 8 * 1024 * 1024
#: Error bodies are read up to this size and only reported in excerpts.
MAX_ERROR_BYTES = 64 * 1024
#: Longest single SSE line.
MAX_SSE_LINE_BYTES = 1024 * 1024
#: Largest whole SSE stream of one request.
MAX_SSE_STREAM_BYTES = 128 * 1024 * 1024
#: httpx's own default timeout, kept for the fixed vendor hosts.
PUBLIC_CLIENT_TIMEOUT_SECONDS = 5.0

if TYPE_CHECKING:
    #: Annotation-only names of the clients this module creates. Adapters
    #: accept an injected client of these types and never construct one;
    #: at runtime the names do not exist, so they cannot build an unpinned one.
    AsyncHttpClient: TypeAlias = httpx.AsyncClient
    SyncHttpClient: TypeAlias = httpx.Client


class ProviderEndpointError(ProviderResponseError):
    """A provider base URL is malformed or resolves to a forbidden address."""

    def __init__(self, message: str, *, provider: str = "") -> None:
        super().__init__(message, provider=provider, is_retryable=False)


def normalize_hosts(hosts: Collection[str]) -> frozenset[str]:
    """Normalize an allowlist of private provider hosts (lowercase, no [])."""
    return frozenset(
        str(host).strip().lower().strip("[]") for host in hosts if str(host).strip()
    )


def validate_provider_base_url(
    base_url: str, *, private_hosts: Collection[str] = ()
) -> str:
    """Validate a provider base URL syntactically; return it without ``/`` end.

    http(s) with a host, no user info, query or fragment, and no IP literal
    of a private or local network unless it is in *private_hosts*. Host
    names are resolved and checked when a request is sent.

    Raises:
        ValueError: If the URL is not acceptable.
    """
    cleaned = (base_url or "").strip()
    if not cleaned:
        raise ValueError("base_url is required")
    if any(ord(char) < 0x21 or ord(char) == 0x7F for char in cleaned):
        raise ValueError("base_url must not contain spaces or control characters")
    parsed = urlsplit(cleaned)
    try:
        port = parsed.port
    except ValueError:
        raise ValueError("base_url has an invalid port") from None
    if (
        parsed.scheme.lower() not in ("http", "https")
        or not parsed.hostname
        or (port is not None and not 1 <= port <= 65535)
    ):
        raise ValueError("base_url must be an http(s) URL with a host")
    if "@" in parsed.netloc or "?" in cleaned or "#" in cleaned:
        raise ValueError("base_url must not contain user info, a query or a fragment")
    host = parsed.hostname.lower()
    try:
        literal = ipaddress.ip_address(host)
    except ValueError:
        literal = None
    if (
        literal is not None
        and not is_public_address(literal)
        and host not in normalize_hosts(private_hosts)
    ):
        raise ValueError("base_url must not target a private or local address")
    return cleaned.rstrip("/")


@dataclass(frozen=True)
class ProviderEndpoint:
    """A provider host and the addresses every connection is pinned to."""

    host: str
    addresses: tuple[str, ...]


def _any_addresses(host: str, port: int) -> tuple[str, ...]:
    """Resolve an operator-allowed private host once."""
    try:
        results = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except (OSError, UnicodeError, ValueError):
        raise EgressError(f"Host {host!r} could not be resolved") from None
    addresses = tuple(dict.fromkeys(str(result[4][0]) for result in results))
    if not addresses:
        raise EgressError(f"Host {host!r} could not be resolved")
    return addresses


def resolve_endpoint(
    base_url: str, *, provider: str, private_hosts: Collection[str] = ()
) -> ProviderEndpoint:
    """Validate *base_url* and resolve its host to the addresses to pin.

    Hosts in *private_hosts* may resolve to private addresses; every other
    host must resolve to public addresses only. Blocking (DNS); async callers
    use :func:`aresolve_endpoint`.

    Raises:
        ProviderEndpointError: If the URL is invalid or not allowed.
    """
    allowed = normalize_hosts(private_hosts)
    try:
        cleaned = validate_provider_base_url(base_url, private_hosts=allowed)
    except ValueError as exc:
        raise ProviderEndpointError(str(exc), provider=provider) from None
    parsed = urlsplit(cleaned)
    host = (parsed.hostname or "").lower()
    port = parsed.port or (443 if parsed.scheme.lower() == "https" else 80)
    try:
        if host in allowed:
            addresses = _any_addresses(host, port)
        else:
            addresses = resolve_public_addresses(host, port)
    except EgressError as exc:
        raise ProviderEndpointError(
            f"Provider endpoint is not reachable: {exc}", provider=provider
        ) from None
    return ProviderEndpoint(host=host, addresses=addresses)


async def aresolve_endpoint(
    base_url: str, *, provider: str, private_hosts: Collection[str] = ()
) -> ProviderEndpoint:
    """Resolve like :func:`resolve_endpoint` without blocking the event loop."""
    return await asyncio.to_thread(
        resolve_endpoint, base_url, provider=provider, private_hosts=private_hosts
    )


@asynccontextmanager
async def provider_client(
    base_url: str,
    *,
    provider: str,
    http_timeout: httpx.Timeout | float,
    private_hosts: Collection[str] = (),
    client: httpx.AsyncClient | None = None,
) -> AsyncGenerator[httpx.AsyncClient, None]:
    """Yield an async client pinned to *base_url*'s checked addresses."""
    if client is not None:
        yield client
        return
    endpoint = await aresolve_endpoint(
        base_url, provider=provider, private_hosts=private_hosts
    )
    async with pinned_client(
        endpoint.host, endpoint.addresses, http_timeout=http_timeout
    ) as pinned:
        yield pinned


@asynccontextmanager
async def pinned_client(
    host: str,
    addresses: tuple[str, ...],
    *,
    http_timeout: httpx.Timeout | float,
    transport: httpx.AsyncBaseTransport | None = None,
) -> AsyncGenerator[httpx.AsyncClient, None]:
    """Yield an async client that connects only to *host*'s checked *addresses*.

    Redirects are never followed (callers check every hop) and proxies from
    the environment are ignored. *transport* replaces the pinned socket
    layer (tests use ``MockTransport``).
    """
    async with httpx.AsyncClient(
        transport=transport or async_pinned_transport(host, addresses),
        timeout=http_timeout,
        follow_redirects=False,
        trust_env=False,
    ) as pinned:
        yield pinned


@contextmanager
def provider_sync_client(
    base_url: str,
    *,
    provider: str,
    http_timeout: httpx.Timeout | float,
    private_hosts: Collection[str] = (),
    client: httpx.Client | None = None,
) -> Generator[httpx.Client, None, None]:
    """Yield a sync client pinned to *base_url*'s checked addresses."""
    if client is not None:
        yield client
        return
    endpoint = resolve_endpoint(
        base_url, provider=provider, private_hosts=private_hosts
    )
    with httpx.Client(
        transport=pinned_transport(endpoint.host, endpoint.addresses),
        timeout=http_timeout,
        follow_redirects=False,
        trust_env=False,
    ) as pinned:
        yield pinned


@asynccontextmanager
async def public_client(
    *,
    http_timeout: httpx.Timeout | float = PUBLIC_CLIENT_TIMEOUT_SECONDS,
    client: httpx.AsyncClient | None = None,
) -> AsyncGenerator[httpx.AsyncClient, None]:
    """Yield an async client for a fixed vendor host such as ChatGPT."""
    if client is not None:
        yield client
        return
    async with httpx.AsyncClient(timeout=http_timeout) as owned:
        yield owned


def _too_large(limit: int, provider: str, label: str) -> ProviderResponseError:
    return ProviderResponseError(
        f"{label} response exceeds {limit} bytes", provider=provider
    )


def _declared_too_large(response: httpx.Response, limit: int) -> bool:
    try:
        return int(response.headers.get("content-length", "0")) > limit
    except ValueError:
        return False


async def read_limited(
    response: httpx.Response, limit: int, *, provider: str, label: str
) -> bytes:
    """Read a streamed body of at most *limit* bytes or raise."""
    if _declared_too_large(response, limit):
        raise _too_large(limit, provider, label)
    body = bytearray()
    async for chunk in response.aiter_bytes():
        body.extend(chunk)
        if len(body) > limit:
            raise _too_large(limit, provider, label)
    return bytes(body)


def read_limited_sync(
    response: httpx.Response, limit: int, *, provider: str, label: str
) -> bytes:
    """Sync :func:`read_limited`."""
    if _declared_too_large(response, limit):
        raise _too_large(limit, provider, label)
    body = bytearray()
    for chunk in response.iter_bytes():
        body.extend(chunk)
        if len(body) > limit:
            raise _too_large(limit, provider, label)
    return bytes(body)


#: Failures while reading an error body; what arrived before is kept.
_ERROR_READ_FAILURES = (httpx.HTTPError, httpx.StreamError)


class _ErrorBody:
    """The bounded prefix of an HTTP error body."""

    def __init__(self) -> None:
        self._body = bytearray()

    def add(self, chunk: bytes) -> bool:
        """Append *chunk*; return True once the prefix is full."""
        self._body.extend(chunk)
        return len(self._body) >= MAX_ERROR_BYTES

    def text(self, limit: int, *, failed: bool) -> str:
        """Return at most *limit* characters; a failed empty read is marked."""
        if failed and not self._body:
            return "<unreadable body>"
        prefix = bytes(self._body[:MAX_ERROR_BYTES])
        return prefix.decode("utf-8", errors="replace")[:limit]


async def read_error_text(response: httpx.Response, limit: int) -> str:
    """Return at most *limit* characters of an error body; never raises."""
    body = _ErrorBody()
    try:
        async for chunk in response.aiter_bytes():
            if body.add(chunk):
                break
    except _ERROR_READ_FAILURES:
        return body.text(limit, failed=True)
    return body.text(limit, failed=False)


def read_error_text_sync(response: httpx.Response, limit: int) -> str:
    """Sync :func:`read_error_text`."""
    body = _ErrorBody()
    try:
        for chunk in response.iter_bytes():
            if body.add(chunk):
                break
    except _ERROR_READ_FAILURES:
        return body.text(limit, failed=True)
    return body.text(limit, failed=False)


__all__ = [
    "MAX_CATALOG_BYTES",
    "MAX_ERROR_BYTES",
    "MAX_RESPONSE_BYTES",
    "MAX_SSE_LINE_BYTES",
    "MAX_SSE_STREAM_BYTES",
    "PUBLIC_CLIENT_TIMEOUT_SECONDS",
    "AsyncHttpClient",
    "ProviderEndpoint",
    "ProviderEndpointError",
    "SyncHttpClient",
    "aresolve_endpoint",
    "normalize_hosts",
    "provider_client",
    "provider_sync_client",
    "public_client",
    "read_error_text",
    "read_error_text_sync",
    "read_limited",
    "read_limited_sync",
    "resolve_endpoint",
    "validate_provider_base_url",
]
