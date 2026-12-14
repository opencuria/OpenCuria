"""Forward HTTP traffic to a process inside a workspace.

Each upstream connection is a workspace-local TCP stream through the runner
(:class:`WorkspaceByteStream`); HTTP/1.1 runs over it with httpcore and
WebSockets with wsproto (:mod:`.websocket_proxy`). The process sees requests
as if a client in the workspace called ``http://localhost:<port>``: ``Host``
is rewritten (dev servers often only accept localhost) and
``X-Forwarded-Host``/``-Proto`` name the host and scheme the client used.
Redirects and cookies are mapped back under the upstream's base path, so
clients follow them without knowing the mapping. Bodies stream in both
directions, so server-sent events and large downloads work; a client
disconnect closes the upstream connection.

Ingresses (the mobile app gateway, web previews) describe each request's
target as an :class:`Upstream`; its filters add what only they need.
"""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import json
import ssl
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

import httpcore
import structlog
from typing_extensions import override

from apps.harness.access.base import StreamClosedError, WorkspaceByteStream
from common.public_egress import TcpOnlyBackend, TcpTarget

log = structlog.get_logger(__name__)

#: An ASGI scope or event, as servers deliver them.
ASGIMessage = dict[str, Any]
ASGIReceive = Callable[[], Awaitable[ASGIMessage]]
ASGISend = Callable[[ASGIMessage], Awaitable[None]]
StreamOpener = Callable[[], Awaitable[WorkspaceByteStream]]
#: HTTP headers as ASGI and httpcore carry them (lowercase names).
Headers = list[tuple[bytes, bytes]]
#: Rewrites a response body while it streams.
BodyFilter = Callable[[AsyncIterator[bytes]], AsyncIterator[bytes]]
#: Maps a redirect target ``host``, ``port`` to the public path prefix of that
#: backend; None leaves the URL as it is.
Locator = Callable[[str, int], str | None]


#: Adjusts a response's mapped headers (status, headers) and may rewrite its
#: body; WebSocket handshake answers pass through it as well. It may refuse
#: the response with :class:`ResponseRefusedError` before anything is sent.
ResponseFilter = Callable[[int, Headers], tuple[Headers, BodyFilter | None]]
#: Adjusts the mapped request headers for the process.
RequestFilter = Callable[[Headers], Headers]

#: Connection-level headers never forwarded in either direction.
HOP_BY_HOP = frozenset(
    {
        b"connection",
        b"keep-alive",
        b"proxy-authenticate",
        b"proxy-authorization",
        b"proxy-connection",
        b"te",
        b"trailer",
        b"transfer-encoding",
        b"upgrade",
    }
)
#: Request headers the gateway owns or that must not reach the process.
_REQUEST_DROPPED = HOP_BY_HOP | {
    b"host",
    b"expect",
    b"forwarded",
    b"x-forwarded-for",
    b"x-forwarded-host",
    b"x-forwarded-prefix",
    b"x-forwarded-proto",
}
LOOPBACK_HOSTS = frozenset(
    {
        "localhost",
        "127.0.0.1",
        "::1",
        "0.0.0.0",  # noqa: S104 -- a redirect host to map, never a bind address
    }
)
MAX_CHUNK = WorkspaceByteStream.MAX_CHUNK_SIZE
#: Read timeout while waiting for the response head or a WebSocket handshake.
HEAD_TIMEOUT = 300.0


@dataclass(frozen=True)
class Upstream:
    """One request's target: a port in the workspace and where clients see it."""

    open_stream: StreamOpener
    #: Port inside the workspace.
    port: int
    #: Host (with port) the client called; ``X-Forwarded-Host``.
    public_host: str
    #: Path on the public host that maps to ``/`` of the process.
    base_path: str = ""
    #: Scheme the client called; ``X-Forwarded-Proto``.
    public_scheme: str = "http"
    #: Redirect targets beyond the process's own loopback port.
    locate: Locator | None = None
    request_filter: RequestFilter | None = None
    response_filter: ResponseFilter | None = None
    #: Path prefix of the process's cookies; None scopes them under
    #: ``base_path`` like redirects.
    cookie_path: str | None = None


class UpstreamError(Exception):
    """The workspace process could not be reached or broke the connection."""


class ResponseRefusedError(Exception):
    """A response filter withheld the process's answer from the client."""

    def __init__(self, error: GatewayError) -> None:
        super().__init__(error.message)
        self.error = error


# -- Header mapping ------------------------------------------------------


def upstream_headers(headers: Headers, upstream: Upstream) -> tuple[Headers, bool]:
    """Request headers for the process and whether the request has a body."""
    out: Headers = [(b"host", f"localhost:{upstream.port}".encode())]
    length = chunked = False
    for name, value in headers:
        lower = name.lower()
        if lower == b"content-length":
            length = value.strip() not in (b"", b"0")
        elif lower == b"transfer-encoding":
            chunked = True
        if lower in _REQUEST_DROPPED or lower.startswith(b"sec-websocket-"):
            continue
        out.append((lower, value))
    if chunked and not length:
        out.append((b"transfer-encoding", b"chunked"))
    out.append((b"x-forwarded-host", upstream.public_host.encode()))
    out.append((b"x-forwarded-proto", upstream.public_scheme.encode()))
    if upstream.request_filter is not None:
        out = upstream.request_filter(out)
    return out, length or chunked


def rewrite_location(value: str, upstream: Upstream) -> str:
    """Map a redirect target under the base path when it points at a backend."""
    if value.startswith("/") and not value.startswith("//"):
        return upstream.base_path + value
    try:
        parts = urlsplit(f"http:{value}" if value.startswith("//") else value)
        port = parts.port
    except ValueError:
        return value
    host = (parts.hostname or "").lower()
    if parts.scheme not in ("http", "https", "ws", "wss") or not host:
        return value
    rest = (parts.path or "/") + (f"?{parts.query}" if parts.query else "")
    rest += f"#{parts.fragment}" if parts.fragment else ""
    target_port = port or (443 if parts.scheme in ("https", "wss") else 80)
    if host in LOOPBACK_HOSTS and target_port == upstream.port:
        return upstream.base_path + rest
    base = upstream.locate(host, target_port) if upstream.locate else None
    return value if base is None else base + rest


def rewrite_set_cookie(value: str, upstream: Upstream) -> str:
    """Scope a cookie under the cookie path of its backend (host-only)."""
    name_value, *attributes = value.split(";")
    kept: list[str] = []
    path = "/"
    for attribute in attributes:
        key, _, raw = attribute.strip().partition("=")
        if key.lower() == "domain":
            continue
        if key.lower() == "path":
            path = raw.strip() if raw.strip().startswith("/") else "/"
            continue
        if attribute.strip():
            kept.append(attribute.strip())
    prefix = (
        upstream.base_path if upstream.cookie_path is None else upstream.cookie_path
    )
    return "; ".join([name_value.strip(), *kept, f"Path={prefix}{path}"])


#: Response headers whose value points into the workspace.
_RESPONSE_REWRITES: dict[bytes, Callable[[str, Upstream], str]] = {
    b"location": rewrite_location,
    b"set-cookie": rewrite_set_cookie,
}


def downstream_headers(
    headers: Headers, upstream: Upstream, status: int = 200
) -> tuple[Headers, BodyFilter | None]:
    """Response headers for the client, with redirects and cookies mapped.

    Reverse proxies in front of OpenCuria must not buffer responses, or event
    streams arrive late: ``X-Accel-Buffering: no`` tells nginx so. The
    upstream's response filter has the last word and may rewrite the body.
    """
    out: Headers = []
    for name, value in headers:
        lower = name.lower()
        if lower in HOP_BY_HOP:
            continue
        rewrite = _RESPONSE_REWRITES.get(lower)
        mapped = (
            rewrite(value.decode("latin-1"), upstream).encode("latin-1")
            if rewrite is not None
            else value
        )
        out.append((lower, mapped))
    if all(name != b"x-accel-buffering" for name, _ in out):
        out.append((b"x-accel-buffering", b"no"))
    if upstream.response_filter is None:
        return out, None
    return upstream.response_filter(status, out)


def error_body(message: str, code: str) -> bytes:
    """JSON error body in the API's ``{detail, code}`` shape."""
    return json.dumps({"detail": message, "code": code}).encode()


@dataclass(frozen=True)
class GatewayError:
    """A refusal: HTTP status, ``{detail, code}`` body and a retry hint."""

    status: int
    message: str
    code: str
    retry_after: int | None = None


async def send_error(
    scope: ASGIMessage,
    send: ASGISend,
    error: GatewayError,
    *,
    extra_headers: Headers | None = None,
    document: bytes | None = None,
) -> None:
    """Refuse an HTTP request or WebSocket handshake with a gateway error.

    The body is the JSON error, or *document* (HTML) for browsers that
    navigated. WebSockets get the same HTTP answer when the server supports
    denial responses, otherwise a close code (1013 "try again later" for 503).
    """
    status, message, code = error.status, error.message, error.code
    content_type = b"application/json" if document is None else b"text/html"
    headers = [
        (
            b"content-type",
            content_type + (b"" if document is None else b"; charset=utf-8"),
        ),
        (b"cache-control", b"no-store"),
        (b"x-opencuria-error", code.encode()),
        *(extra_headers or []),
    ]
    if error.retry_after is not None:
        headers.append((b"retry-after", str(error.retry_after).encode()))
    if scope["type"] == "http":
        prefix = "http.response"
    elif "websocket.http.response" in scope.get("extensions", {}):
        prefix = "websocket.http.response"
    else:
        await send({"type": "websocket.close", "code": 1013 if status == 503 else 1011})
        return
    body = error_body(message, code) if document is None else document
    await send({"type": f"{prefix}.start", "status": status, "headers": headers})
    await send({"type": f"{prefix}.body", "body": body})


# -- httpcore over workspace streams --------------------------------------


class _StreamConnection(httpcore.AsyncNetworkStream):
    """An httpcore network stream backed by a workspace byte stream."""

    def __init__(self, stream: WorkspaceByteStream) -> None:
        self._stream = stream
        self._pending = b""
        self._eof = False

    @override
    async def read(self, max_bytes: int, timeout: float | None = None) -> bytes:
        if not self._pending and not self._eof:
            try:
                chunk = await asyncio.wait_for(self._stream.receive(), timeout)
            except TimeoutError as exc:
                raise httpcore.ReadTimeout("The process did not answer.") from exc
            except StreamClosedError as exc:
                raise httpcore.ReadError(str(exc)) from exc
            if not chunk:
                self._eof = True
            self._pending = chunk
        data, self._pending = self._pending[:max_bytes], self._pending[max_bytes:]
        return data

    @override
    async def write(self, buffer: bytes, timeout: float | None = None) -> None:
        for start in range(0, len(buffer), MAX_CHUNK):
            try:
                await asyncio.wait_for(
                    self._stream.send(bytes(buffer[start : start + MAX_CHUNK])),
                    timeout,
                )
            except TimeoutError as exc:
                raise httpcore.WriteTimeout("The process stopped reading.") from exc
            except StreamClosedError as exc:
                raise httpcore.WriteError(str(exc)) from exc

    @override
    async def aclose(self) -> None:
        with contextlib.suppress(Exception):
            await self._stream.aclose()

    @override
    async def start_tls(
        self,
        ssl_context: ssl.SSLContext,
        server_hostname: str | None = None,
        timeout: float | None = None,
    ) -> httpcore.AsyncNetworkStream:
        raise NotImplementedError("Workspace streams carry plain HTTP only.")

    @override
    def get_extra_info(self, info: str) -> object:
        return None


class _WorkspaceBackend(TcpOnlyBackend):
    """httpcore network backend whose connections open workspace streams."""

    def __init__(self, open_stream: StreamOpener) -> None:
        self._open_stream = open_stream

    @override
    async def open_tcp(self, target: TcpTarget) -> httpcore.AsyncNetworkStream:
        try:
            stream = await asyncio.wait_for(self._open_stream(), target.timeout)
        except TimeoutError as exc:
            raise httpcore.ConnectTimeout("The workspace did not connect.") from exc
        except (RuntimeError, OSError) as exc:
            # Runner stream failures; service errors (e.g. no free
            # connection) propagate with their own status.
            raise httpcore.ConnectError(str(exc)) from exc
        return _StreamConnection(stream)

    @override
    async def sleep(self, seconds: float) -> None:
        await asyncio.sleep(seconds)


class _ClientGoneError(Exception):
    """The client closed its request before the response was complete."""


async def _await_disconnect(receive: ASGIReceive) -> None:
    while (await receive())["type"] != "http.disconnect":
        pass


async def forward_http(
    scope: ASGIMessage,
    receive: ASGIReceive,
    send: ASGISend,
    upstream: Upstream,
    path: str,
) -> None:
    """Forward one HTTP request and stream the response back.

    Raises:
        UpstreamError: When the process could not be reached before a
            response started (the caller answers with an error).
    """
    headers, has_body = upstream_headers(list(scope.get("headers", [])), upstream)
    body_done = asyncio.Event()
    if not has_body:
        body_done.set()

    async def body() -> AsyncIterator[bytes]:
        try:
            while True:
                message = await receive()
                if message["type"] == "http.disconnect":
                    raise _ClientGoneError
                if message.get("body"):
                    yield message["body"]
                if not message.get("more_body", False):
                    return
        finally:
            body_done.set()

    query = scope.get("query_string", b"")
    target = path.encode("latin-1") + (b"?" + query if query else b"")
    request = httpcore.Request(
        scope["method"],
        httpcore.URL(
            scheme=b"http", host=b"localhost", port=upstream.port, target=target
        ),
        headers=headers,
        content=body() if has_body else None,
        # No read timeout: event streams and long polls may idle for long.
        # No connect timeout: opening a stream bounds its own wait for a free
        # connection and answers 503 when there is none.
        extensions={"timeout": {"connect": None, "read": None, "write": 60.0}},
    )

    async def watch() -> None:
        await body_done.wait()
        await _await_disconnect(receive)

    pool = httpcore.AsyncConnectionPool(
        network_backend=_WorkspaceBackend(upstream.open_stream),
        max_connections=1,
        keepalive_expiry=0.0,
    )
    async with pool:
        watching = asyncio.create_task(watch())
        try:
            response = await _response_head(
                asyncio.create_task(pool.handle_async_request(request)), watching
            )
            if response is None:
                return  # The client went away before the process answered.
            try:
                await _stream_response(response, send, upstream, watching)
            finally:
                await response.aclose()
        finally:
            watching.cancel()
            await asyncio.gather(watching, return_exceptions=True)


async def _response_head(
    requesting: asyncio.Task[httpcore.Response], watching: asyncio.Task[None]
) -> httpcore.Response | None:
    """Wait for the response head, a client disconnect or the head timeout."""
    done, _ = await asyncio.wait(
        {requesting, watching},
        timeout=HEAD_TIMEOUT,
        return_when=asyncio.FIRST_COMPLETED,
    )
    if requesting not in done:
        requesting.cancel()
        await asyncio.gather(requesting, return_exceptions=True)
        if watching in done:
            return None
        raise UpstreamError("The process did not answer within five minutes.")
    try:
        return requesting.result()
    except _ClientGoneError:
        return None
    except (httpcore.TimeoutException, httpcore.NetworkError) as exc:
        raise UpstreamError(str(exc) or type(exc).__name__) from exc
    except httpcore.ProtocolError as exc:
        raise UpstreamError(f"The process broke the HTTP protocol: {exc}") from exc


async def _stream_response(
    response: httpcore.Response,
    send: ASGISend,
    upstream: Upstream,
    watching: asyncio.Task[None],
) -> None:
    """Send the response to the client until it is complete or it leaves."""
    headers, body_filter = downstream_headers(
        list(response.headers), upstream, response.status
    )
    await send(
        {"type": "http.response.start", "status": response.status, "headers": headers}
    )
    chunks = response.aiter_stream()
    if body_filter is not None:
        chunks = body_filter(chunks)

    async def pump() -> None:
        async for chunk in chunks:
            await send({"type": "http.response.body", "body": chunk, "more_body": True})
        await send({"type": "http.response.body", "body": b""})

    pumping = asyncio.create_task(pump())
    try:
        await asyncio.wait({pumping, watching}, return_when=asyncio.FIRST_COMPLETED)
    finally:
        pumping.cancel()
        await asyncio.gather(pumping, return_exceptions=True)
    if not pumping.cancelled() and pumping.exception():
        # The response already started: the connection to the client breaks.
        log.info("gateway_response_aborted", error=str(pumping.exception()))


async def fetch_head(
    upstream: Upstream, method: str, target: str, headers: Headers
) -> tuple[int, Headers]:
    """Send a request without body and return the answer's status and headers.

    *headers* go as they are (plus ``Host`` and the forwarded host): the
    upstream's request filter does not run. The body is read and dropped.

    Raises:
        UpstreamError: When the process could not be reached or broke HTTP.
    """
    plain = dataclasses.replace(upstream, request_filter=None)
    forwarded, _ = upstream_headers(headers, plain)
    request = httpcore.Request(
        method,
        httpcore.URL(
            scheme=b"http",
            host=b"localhost",
            port=upstream.port,
            target=target.encode("latin-1"),
        ),
        headers=forwarded,
        extensions={"timeout": {"connect": None, "read": 60.0, "write": 60.0}},
    )
    pool = httpcore.AsyncConnectionPool(
        network_backend=_WorkspaceBackend(upstream.open_stream),
        max_connections=1,
        keepalive_expiry=0.0,
    )
    try:
        async with pool:
            response = await pool.handle_async_request(request)
            try:
                async for _ in response.aiter_stream():
                    pass
            finally:
                await response.aclose()
    except (httpcore.TimeoutException, httpcore.NetworkError) as exc:
        raise UpstreamError(str(exc) or type(exc).__name__) from exc
    except httpcore.ProtocolError as exc:
        raise UpstreamError(f"The process broke the HTTP protocol: {exc}") from exc
    return response.status, [(name.lower(), value) for name, value in response.headers]
