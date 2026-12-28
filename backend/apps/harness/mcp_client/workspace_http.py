"""httpcore/httpx bridge: workspace TCP byte streams as HTTP transport.

HTTP bytes for MCP ``streamable_http``/``sse`` servers without OAuth travel
through :meth:`WorkspaceAccessor.open_tcp(host, port, tls, server_hostname)`,
so servers on the workspace's localhost or network stay reachable and the
backend never resolves DNS or opens sockets for them. Servers that carry an
OAuth bearer token never use this bridge (see :mod:`.public_http`). The bridge:

- parses the MCP server URL once and pins the origin (scheme/host/port);
- opens one workspace TCP connection per HTTP request (stateless relay;
  keep-alive is not required by the MCP SDK clients);
- speaks HTTP/1.1 with ``Content-Length`` framing plus chunked request
  and response bodies and SSE event streams;
- lets the workspace relay terminate TLS (``tls=True`` + SNI host);
  ``start_tls`` therefore reopens the relay with ``tls=True``
  (plain bytes are never written before the upgrade) or errors when
  TLS is already terminated upstream;
- builds an :class:`httpx.AsyncHTTPTransport` subclass with a custom
  pool using this backend, wrapped in an :class:`httpx.AsyncClient`
  with ``trust_env=False``, no proxies, and same-origin redirects only.
  ``verify=False`` on the client only disables httpx's *own* (unused
  here) TLS layer — no backend socket exists; the workspace relay is
  the verifying endpoint.

Response/SSE body bounds: the workspace byte stream itself is a bounded
64 KiB-chunk queue (~4 MiB via ``STREAM_QUEUE_DEPTH``); an overflowing
peer fails the stream closed instead of buffering unboundedly (see
``RunnerStreamMux.deliver_output``). One message, a JSON body or an event,
is limited by :mod:`.http_messages`.
"""

from __future__ import annotations

import re
import ssl
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass
from typing import Protocol, TypeAlias
from urllib.parse import urlparse

import anyio
import httpcore
import httpx
import structlog
from httpcore._backends.base import SOCKET_OPTION
from typing_extensions import override

from apps.harness.access.base import ACCESSOR_FAILURES, WorkspaceByteStream
from apps.harness.access.runner_streams import validate_workspace_host

from .http_messages import limit_messages
from .streams import ByteStream

log = structlog.get_logger(__name__)

REQUIRED_SCHEMES = ("http", "https")

_HEADER_NAME_RE = re.compile(r"^[!#$%&'*+\-.^_`|~0-9A-Za-z]+$")

#: What closing a relay raises once the workspace side is gone.
_RELAY_FAILURES: tuple[type[Exception], ...] = (
    *ACCESSOR_FAILURES,
    anyio.ClosedResourceError,
    anyio.BrokenResourceError,
)


def _validate_host(host: str) -> str:
    """Validate a DNS host / IP literal / localhost (fail-closed)."""
    try:
        return validate_workspace_host(host)
    except ValueError:
        raise ValueError("MCP HTTP url has no valid host") from None


class TcpOpener(Protocol):
    """Opens workspace-local TCP streams (a :class:`WorkspaceAccessor`)."""

    def open_tcp(
        self,
        host: str,
        port: int,
        *,
        tls: bool = False,
        server_hostname: str | None = None,
        timeout: float | None = None,
    ) -> Awaitable[ByteStream]:
        """Open a relay to *host*:*port* inside the workspace."""
        ...


@dataclass(frozen=True)
class TlsRelay:
    """Where a plain relay reopens with TLS terminated in the workspace."""

    opener: TcpOpener
    host: str
    port: int
    timeout: float | None = None


async def _close_quietly(stream: ByteStream) -> None:
    """Half-close and close *stream*; a failing relay is already gone."""
    for step in (stream.send_eof, stream.aclose):
        try:
            await step()
        except _RELAY_FAILURES:
            log.debug("workspace_relay_close_failed", exc_info=True, secret_safe=True)


class WorkspaceNetworkStream(httpcore.AsyncNetworkStream):
    """One open workspace TCP stream adapted to httpcore.

    Plain origins use the relay stream as-is. For ``https`` origins
    httpcore calls :meth:`start_tls`; the relay cannot upgrade in place,
    so the stream first shuts the plain relay (half-close + close) and
    then reopens the workspace connection with ``tls=True``
    (verification + SNI terminate in the workspace relay) and swaps the
    underlying byte stream. No HTTP plaintext is written before the
    reopened relay exists: httpcore only calls ``write`` after the
    ``start_tls`` future resolves.
    """

    def __init__(
        self,
        stream: ByteStream,
        *,
        relay: TlsRelay | None = None,
        already_tls: bool = False,
    ) -> None:
        self._stream = stream
        self._relay = relay
        self._already_tls = already_tls
        self._closed = False

    @override
    async def read(self, max_bytes: int, timeout: float | None = None) -> bytes:
        """Read the next chunk (``b""`` marks EOF)."""
        if self._closed:
            return b""
        if timeout is not None and timeout > 0:
            try:
                with anyio.fail_after(timeout):
                    return await self._stream.receive()
            except TimeoutError as exc:
                raise TimeoutError("workspace stream read timed out") from exc
        return await self._stream.receive()

    @override
    async def write(self, buffer: bytes, timeout: float | None = None) -> None:
        """Write raw bytes to the workspace stream."""
        if self._closed:
            raise OSError("stream is closed")
        # The generic runner accepts <=64 KiB per input event. httpcore
        # can write larger POST bodies (notably MCP tool arguments).
        for offset in range(0, len(buffer), WorkspaceByteStream.MAX_CHUNK_SIZE):
            await self._stream.send(
                bytes(buffer[offset : offset + WorkspaceByteStream.MAX_CHUNK_SIZE])
            )

    @override
    async def aclose(self) -> None:
        """Close the workspace stream (idempotent)."""
        if self._closed:
            return
        self._closed = True
        await _close_quietly(self._stream)

    @override
    async def start_tls(
        self,
        ssl_context: ssl.SSLContext,
        server_hostname: str | None = None,
        timeout: float | None = None,
    ) -> httpcore.AsyncNetworkStream:
        """Upgrade to TLS by reopening the relay with ``tls=True``.

        Certificate verification and SNI terminate in the workspace relay
        (see ``runner/src/services/sessions/streams/tcp_relay.py``); the
        backend never sees plaintext or performs its own handshake. The
        plain relay is
        half-closed + closed first so no stale bytes leak, then the
        TLS relay is opened with the validated SNI host. Calling
        ``start_tls`` twice raises a consistent error instead of
        silently stacking.
        """
        if self._already_tls:
            raise RuntimeError(
                "TLS is already terminated by the workspace relay; "
                "start_tls must not be called again"
            )
        relay = self._relay
        if relay is None or not relay.host or not relay.port:
            raise RuntimeError("start_tls has no workspace relay to upgrade")
        sni = _validate_host((server_hostname or relay.host).strip())
        if sni.lower() != relay.host.lower():
            raise RuntimeError("start_tls SNI does not match the pinned host")
        await _close_quietly(self._stream)
        self._stream = await relay.opener.open_tcp(
            relay.host,
            relay.port,
            tls=True,
            server_hostname=sni,
            timeout=timeout if timeout is not None else relay.timeout,
        )
        self._already_tls = True
        return self

    @override
    def get_extra_info(self, info: str) -> None:
        """Return no transport extra info: no backend socket exists."""


class WorkspaceNetworkBackend(httpcore.AsyncNetworkBackend):
    """httpcore backend opening all connections via the workspace accessor."""

    def __init__(self, accessor: TcpOpener) -> None:
        self._accessor = accessor
        self.opened: list[tuple[str, int, bool, str | None]] = []

    @override
    async def connect_tcp(
        self,
        host: str,
        port: int,
        timeout: float | None = None,
        local_address: str | None = None,
        socket_options: Iterable[SOCKET_OPTION] | None = None,
    ) -> WorkspaceNetworkStream:
        """Open a workspace TCP stream (TLS decided per origin scheme).

        httpcore always calls ``connect_tcp`` first and then ``start_tls``
        for ``https`` origins. The accessor opens a plain relay here; the
        ``https`` upgrade happens in :meth:`WorkspaceNetworkStream.start_tls`
        by reopening the relay with ``tls=True`` (verified + SNI in the
        workspace). The ``(host, port, tls, sni)`` tuples in
        :attr:`opened` prove no backend socket was used.
        """
        self.opened.append((host, int(port), False, None))
        raw = await self._accessor.open_tcp(
            host, int(port), tls=False, server_hostname=None, timeout=timeout
        )
        return WorkspaceNetworkStream(
            raw, relay=TlsRelay(self._accessor, host, int(port), timeout)
        )

    @override
    async def connect_unix_socket(
        self,
        path: str,
        timeout: float | None = None,
        socket_options: Iterable[SOCKET_OPTION] | None = None,
    ) -> WorkspaceNetworkStream:
        """Refuse unix sockets: MCP HTTP only reaches workspace TCP."""
        raise RuntimeError("unix sockets are not supported for MCP HTTP")

    @override
    async def sleep(self, seconds: float) -> None:
        """Sleep on the running event loop."""
        await anyio.sleep(seconds)


def parse_mcp_http_url(url: str) -> tuple[str, str, int, str]:
    """Parse *url* into ``(scheme, host, port, target)``; fail closed.

    Userinfo (``user:pass@``) and fragments are rejected outright —
    they must never reach the workspace relay. The hostname is
    validated explicitly (DNS/IP/localhost); ``urlparse`` quirks alone
    are not trusted.
    """
    raw = (url or "").strip()
    parsed = urlparse(raw)
    scheme = (parsed.scheme or "").lower()
    if scheme not in REQUIRED_SCHEMES:
        raise ValueError("MCP HTTP url must be http(s)")
    if parsed.username or parsed.password:
        raise ValueError("MCP HTTP url must not contain userinfo")
    if parsed.fragment:
        raise ValueError("MCP HTTP url must not contain a fragment")
    host = _validate_host(parsed.hostname or "")
    port = parsed.port or (443 if scheme == "https" else 80)
    if not 1 <= int(port) <= 65535:
        raise ValueError("MCP HTTP url has an invalid port")
    target = parsed.path or "/"
    if parsed.query:
        target += f"?{parsed.query}"
    return scheme, host, int(port), target


def request_origin(url: httpx.URL) -> tuple[str, str, int]:
    """Return ``(scheme, host, port)`` of *url* for origin pinning."""
    scheme = (url.scheme or "").lower()
    return (
        scheme,
        (url.host or "").lower(),
        int(url.port or (443 if scheme == "https" else 80)),
    )


def validate_header_items(headers: dict[str, str] | None) -> dict[str, str]:
    """Validate header names/values (fail-closed on CRLF injection)."""
    cleaned: dict[str, str] = {}
    for name, value in dict(headers or {}).items():
        text_name = str(name)
        text_value = str(value)
        if not _HEADER_NAME_RE.match(text_name):
            raise ValueError("MCP HTTP header name is invalid")
        if any(mark in text_value for mark in ("\r", "\n", "\x00")):
            raise ValueError("MCP HTTP header value is invalid")
        if any(mark in text_name for mark in ("\r", "\n", "\x00")):
            raise ValueError("MCP HTTP header name is invalid")
        cleaned[text_name] = text_value
    return cleaned


class WorkspaceHTTPTransport(httpx.AsyncHTTPTransport):
    """httpx transport pinned to one origin via the workspace accessor."""

    def __init__(
        self,
        accessor: TcpOpener,
        url: str,
        *,
        http1: bool = True,
        limits: httpx.Limits | None = None,
        retries: int = 0,
    ) -> None:
        scheme, host, port, _ = parse_mcp_http_url(url)
        self._origin = (scheme, host.lower(), int(port))
        self._backend = WorkspaceNetworkBackend(accessor)
        pool = httpcore.AsyncConnectionPool(
            http1=http1,
            http2=False,
            network_backend=self._backend,
            max_connections=(limits.max_connections if limits else 10),
            max_keepalive_connections=0,
            retries=retries,
        )
        super().__init__(verify=False, trust_env=False, http1=http1, http2=False)
        # Replace the host-side pool with the workspace-backed pool.
        self._pool = pool

    @override
    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        """Enforce same-origin requests (no cross-origin redirects by hand)."""
        if request_origin(request.url) != self._origin:
            raise httpx.ConnectError(
                f"MCP HTTP request escapes pinned origin {self._origin}: {request.url}",
            )
        return limit_messages(await super().handle_async_request(request))


def build_workspace_http_client(
    accessor: TcpOpener,
    url: str,
    *,
    headers: dict[str, str] | None = None,
    timeout: httpx.Timeout | None = None,
    follow_redirects: bool = True,
) -> tuple[httpx.AsyncClient, WorkspaceHTTPTransport]:
    """Build an :class:`httpx.AsyncClient` bound to the workspace network.

    ``trust_env`` is off and no proxy is configured; redirect following
    stays enabled but :class:`WorkspaceHTTPTransport` pins every hop to
    the original origin, so cross-origin redirects fail closed. Header
    names/values are validated against CRLF injection (Pydantic does
    not cover this transport path).
    """
    _, _, _, _ = parse_mcp_http_url(url)
    transport = WorkspaceHTTPTransport(accessor, url)
    client = httpx.AsyncClient(
        transport=transport,
        headers=validate_header_items(headers),
        timeout=timeout or httpx.Timeout(30.0, read=300.0),
        follow_redirects=follow_redirects,
        trust_env=False,
        cookies=httpx.Cookies(),
    )
    return client, transport


#: Builds one HTTP client for an MCP server from its headers and timeout.
HttpClientFactory: TypeAlias = Callable[
    [dict[str, str], httpx.Timeout], httpx.AsyncClient
]


class PerCallClientFactory(Protocol):
    """The SDK's ``httpx_client_factory`` (``sse_client`` opens one per call)."""

    def __call__(
        self,
        headers: dict[str, str] | None = None,
        timeout: httpx.Timeout | None = None,
        auth: httpx.Auth | None = None,
    ) -> httpx.AsyncClient:
        """Return a fresh client; the SDK enters and closes it."""
        ...


def workspace_client_factory(accessor: TcpOpener, url: str) -> HttpClientFactory:
    """Return a builder of redirect-free clients for *url* in the workspace."""

    def build(headers: dict[str, str], timeout: httpx.Timeout) -> httpx.AsyncClient:
        client, _ = build_workspace_http_client(
            accessor, url, headers=headers, timeout=timeout, follow_redirects=False
        )
        return client

    return build


def per_call_client_factory(
    new_client: HttpClientFactory, base_headers: dict[str, str]
) -> PerCallClientFactory:
    """Adapt *new_client* to the SDK's per-call factory.

    Every SDK call gets a fresh client (the SDK enters and closes it), never
    a shared, already entered one. Call headers extend *base_headers*;
    ``auth`` is the None the caller passes to the SDK, so OAuth clients keep
    their own auth.
    """

    def build(
        headers: dict[str, str] | None = None,
        timeout: httpx.Timeout | None = None,
        auth: httpx.Auth | None = None,
    ) -> httpx.AsyncClient:
        del auth
        merged = dict(base_headers)
        if headers:
            merged.update(headers)
        return new_client(merged, timeout or httpx.Timeout(30.0, read=300.0))

    return build
