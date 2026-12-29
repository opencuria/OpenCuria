"""One HTTP/1.1 request over a workspace stream, with httpcore.

Opening a stream costs a runner round trip, so requests that only read (safe
methods without a body) may go over a kept connection (:class:`KeptStream`)
another such request finished cleanly, if the process announced that it reads
more requests there (Node.js always does; HTTP/1.1 implies it, but programs that
write their answers by hand rarely mean it). The process may have closed it in
the meantime: a request that fails there before its answer starts is sent once
more on a new connection. Everything else gets a connection of its own that
closes afterwards, so it is never sent twice, and a process that misreads a
body cannot mix up the requests that follow.
"""

from __future__ import annotations

import abc
import asyncio
import contextlib
import ssl
from collections.abc import Awaitable, Callable
from typing import TypeVar

import httpcore
import structlog
from typing_extensions import override

from apps.harness.access.base import StreamClosedError, WorkspaceByteStream

log = structlog.get_logger(__name__)

MAX_CHUNK = WorkspaceByteStream.MAX_CHUNK_SIZE
#: Methods whose requests may share a connection and be sent once more.
SAFE_METHODS = frozenset({b"GET", b"HEAD", b"OPTIONS"})


class KeptStream(WorkspaceByteStream, abc.ABC):
    """A workspace stream that can serve another request after this one."""

    #: Whether an earlier request used it; the process may have closed it since.
    reused: bool = False

    @abc.abstractmethod
    def keep(self) -> None:
        """Offer the stream to the next request instead of closing it."""


StreamOpener = Callable[[], Awaitable[WorkspaceByteStream]]
KeptStreamOpener = Callable[[], Awaitable[KeptStream]]
_StreamT = TypeVar("_StreamT", bound=WorkspaceByteStream)


class _StreamConnection(httpcore.AsyncNetworkStream):
    """An httpcore network stream backed by a workspace byte stream."""

    def __init__(self, stream: WorkspaceByteStream) -> None:
        self._stream = stream
        self._pending = b""
        self._eof = False

    @property
    def idle(self) -> bool:
        """Whether the stream is open and everything received was read."""
        return not self._pending and not self._eof and self._stream.idle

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


class _Connection(httpcore.AsyncHTTP11Connection):
    """An HTTP/1.1 connection that knows whether it may serve another request."""

    def __init__(self, origin: httpcore.Origin, stream: WorkspaceByteStream) -> None:
        self._transport = _StreamConnection(stream)
        super().__init__(origin=origin, stream=self._transport)

    @property
    def clean(self) -> bool:
        """Whether request and answer are complete and nothing is left over.

        ``is_idle`` holds only when both ended and neither side closes the
        connection; bytes beyond the answer would be read as the next one.
        """
        return (
            self.is_idle()
            and self._h11_state.trailing_data == (b"", False)
            and self._transport.idle
        )


def _reads_more(response: httpcore.Response) -> bool:
    """Whether the process announced that it reads further requests."""
    return any(
        name.lower() == b"connection"
        and b"keep-alive" in map(bytes.strip, value.lower().split(b","))
        for name, value in response.headers
    )


async def _connect(open_stream: Callable[[], Awaitable[_StreamT]]) -> _StreamT:
    """Open a stream, with the runner's failures as httpcore's.

    Service errors (e.g. no free connection) propagate with their own status.
    """
    try:
        return await open_stream()
    except TimeoutError as exc:
        raise httpcore.ConnectTimeout("The workspace did not connect.") from exc
    except (RuntimeError, OSError) as exc:
        raise httpcore.ConnectError(str(exc)) from exc


class Exchange:
    """One request to a workspace process and its answer.

    Call :meth:`aclose` in any case: it closes or keeps the connection.
    """

    def __init__(
        self,
        request: httpcore.Request,
        open_stream: StreamOpener,
        reuse_stream: KeptStreamOpener | None = None,
    ) -> None:
        """Send *request*, a safe one without a body when *reuse_stream* is given.

        *open_stream* opens a new connection; *reuse_stream* may return a kept
        one.
        """
        self._request = request
        self._open_stream = open_stream
        self._reuse_stream = reuse_stream
        self._connection: _Connection | None = None
        self._kept: KeptStream | None = None
        self._response: httpcore.Response | None = None

    async def head(self) -> httpcore.Response:
        """Send the request and return the response once its head arrived."""
        if self._reuse_stream is None:
            return await self._send(await _connect(self._open_stream))
        stream = await _connect(self._reuse_stream)
        try:
            response = await self._send(stream)
        except (httpcore.NetworkError, httpcore.ProtocolError) as exc:
            if not stream.reused:
                raise
            log.debug("gateway_kept_connection_lost", error_type=type(exc).__name__)
            return await self._send(await _connect(self._open_stream))
        self._kept = stream
        return response

    async def _send(self, stream: WorkspaceByteStream) -> httpcore.Response:
        connection = _Connection(self._request.url.origin, stream)
        self._connection = connection
        try:
            self._response = await connection.handle_async_request(self._request)
        except BaseException:
            await connection.aclose()
            raise
        return self._response

    async def aclose(self) -> None:
        """End the exchange; a connection it left clean may be kept."""
        if self._connection is None:
            return
        kept = None
        try:
            if self._response is not None:
                await self._response.aclose()
                if self._connection.clean and _reads_more(self._response):
                    kept = self._kept
        finally:
            if kept is not None:
                kept.keep()
            else:
                await self._connection.aclose()
