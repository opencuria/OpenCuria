"""A minimal Chrome DevTools Protocol client over a workspace TCP stream.

The backend reaches the shared browser's loopback DevTools port through the
runner's TCP relay (``open_tcp``): nothing about the connection, and no
value sent over it, touches the workspace's argv, environment or files.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
from typing import Any, cast
from urllib.parse import urlsplit

import structlog
from wsproto import ConnectionType, WSConnection
from wsproto.events import (
    AcceptConnection,
    CloseConnection,
    Event,
    Ping,
    RejectConnection,
    Request,
    TextMessage,
)
from wsproto.utilities import ProtocolError

from apps.harness.access.base import (
    StreamClosedError,
    WorkspaceAccessor,
    WorkspaceByteStream,
)

from .shared import CDP_PORT

log = structlog.get_logger(__name__)

_HOST = "127.0.0.1"
#: Seconds to connect, and to wait for one DevTools answer.
_TIMEOUT = 10.0
_MAX_RESPONSE = 1024 * 1024
#: A DevTools message larger than this ends the connection.
_MAX_MESSAGE = 16 * 1024 * 1024

#: A DevTools result or event payload.
CdpObject = dict[str, Any]


class CdpError(RuntimeError):
    """The browser is unreachable or a DevTools call failed."""


async def _http_get(accessor: WorkspaceAccessor, path: str) -> bytes:
    """GET *path* from the DevTools HTTP endpoint and return the body."""
    stream = await accessor.open_tcp(_HOST, CDP_PORT, timeout=_TIMEOUT)
    try:
        request = (
            f"GET {path} HTTP/1.1\r\nHost: {_HOST}:{CDP_PORT}\r\n"
            "Connection: close\r\n\r\n"
        )
        await stream.send(request.encode("ascii"))
        data = b""
        while len(data) <= _MAX_RESPONSE:
            chunk = await asyncio.wait_for(stream.receive(), _TIMEOUT)
            if not chunk:
                break
            data += chunk
            head, separator, body = data.partition(b"\r\n\r\n")
            length = _content_length(head) if separator else None
            if length is not None and len(body) >= length:
                return _ok(head, body[:length])
        head, _, body = data.partition(b"\r\n\r\n")
        return _ok(head, body)
    finally:
        with contextlib.suppress(Exception):
            await stream.aclose()


def _ok(head: bytes, body: bytes) -> bytes:
    """Return the body of a successful answer.

    Raises:
        CdpError: The answer is not a 200.
    """
    if not head.startswith(b"HTTP/1.1 200"):
        raise CdpError("The workspace browser did not answer")
    return body


def _content_length(head: bytes) -> int | None:
    for line in head.split(b"\r\n")[1:]:
        name, _, value = line.partition(b":")
        if name.strip().lower() == b"content-length":
            return int(value.strip())
    return None


class CdpConnection:
    """One DevTools WebSocket to the browser target, with flattened sessions."""

    def __init__(self, stream: WorkspaceByteStream) -> None:
        self._stream = stream
        self._ws = WSConnection(ConnectionType.CLIENT)
        self._next_id = 0
        self._pending: dict[int, asyncio.Future[CdpObject]] = {}
        self._sending = asyncio.Lock()
        self._reader: asyncio.Task[None] | None = None
        self._closed = False

    @classmethod
    async def open(cls, accessor: WorkspaceAccessor) -> CdpConnection:
        """Connect to the shared browser's DevTools endpoint.

        Raises:
            CdpError: The browser does not run or refused the connection.
        """
        try:
            version = json.loads(await _http_get(accessor, "/json/version"))
            url = urlsplit(str(version["webSocketDebuggerUrl"]))
            stream = await accessor.open_tcp(_HOST, CDP_PORT, timeout=_TIMEOUT)
        except (OSError, RuntimeError, KeyError, ValueError, TimeoutError) as exc:
            raise CdpError("The workspace browser is not running") from exc
        connection = cls(stream)
        try:
            await asyncio.wait_for(connection._handshake(url.path), _TIMEOUT)
        except BaseException:
            await connection.aclose()
            raise
        return connection

    async def _send_event(self, event: Event) -> None:
        async with self._sending:
            data = self._ws.send(event)
            size = WorkspaceByteStream.MAX_CHUNK_SIZE
            for start in range(0, len(data), size):
                await self._stream.send(data[start : start + size])

    async def _handshake(self, path: str) -> None:
        await self._send_event(Request(host=f"{_HOST}:{CDP_PORT}", target=path))
        while True:
            chunk = await self._stream.receive()
            try:
                self._ws.receive_data(chunk or None)
                events = list(self._ws.events())
            except ProtocolError as exc:
                raise CdpError("The workspace browser closed DevTools") from exc
            for event in events:
                if isinstance(event, AcceptConnection):
                    self._reader = asyncio.create_task(self._read())
                    return
                if isinstance(event, RejectConnection):
                    raise CdpError("The workspace browser refused DevTools")
            if not chunk:
                raise CdpError("The workspace browser closed DevTools")

    async def _read(self) -> None:
        """Route responses to their callers until the stream ends."""
        parts: list[str] = []
        try:
            while True:
                chunk = await self._stream.receive()
                self._ws.receive_data(chunk or None)
                for event in self._ws.events():
                    if not await self._handle(event, parts):
                        return
                if not chunk:
                    return
        except (StreamClosedError, ProtocolError, CdpError, OSError) as exc:
            log.info("cdp_connection_ended", error_type=type(exc).__name__)
        finally:
            self._closed = True
            for future in self._pending.values():
                if not future.done():
                    future.set_exception(CdpError("DevTools connection closed"))
            self._pending.clear()

    async def _handle(self, event: Event, parts: list[str]) -> bool:
        """Handle one WebSocket event; return False once the peer closed."""
        if isinstance(event, TextMessage):
            parts.append(event.data)
            if sum(map(len, parts)) > _MAX_MESSAGE:
                raise CdpError("DevTools message too large")
            if event.message_finished:
                self._deliver("".join(parts))
                parts.clear()
        elif isinstance(event, Ping):
            await self._send_event(event.response())
        return not isinstance(event, CloseConnection)

    def _deliver(self, text: str) -> None:
        message: object = json.loads(text)
        if not isinstance(message, dict):
            return
        message = cast("CdpObject", message)
        future = self._pending.pop(message.get("id", -1), None)
        if future is None or future.done():
            return  # Events are not needed.
        error = message.get("error")
        if isinstance(error, dict):
            future.set_exception(CdpError(str(cast("CdpObject", error).get("message"))))
        else:
            future.set_result(cast("CdpObject", message.get("result") or {}))

    async def call(
        self,
        method: str,
        params: CdpObject | None = None,
        *,
        session_id: str | None = None,
    ) -> CdpObject:
        """Send one DevTools command and return its result.

        Raises:
            CdpError: The command failed or the connection closed.
        """
        if self._closed:
            raise CdpError("DevTools connection closed")
        self._next_id += 1
        message: CdpObject = {"id": self._next_id, "method": method}
        if params:
            message["params"] = params
        if session_id:
            message["sessionId"] = session_id
        future: asyncio.Future[CdpObject] = asyncio.get_running_loop().create_future()
        self._pending[self._next_id] = future
        try:
            await self._send_event(TextMessage(data=json.dumps(message)))
            return await asyncio.wait_for(future, _TIMEOUT)
        except TimeoutError as exc:
            raise CdpError(f"DevTools call {method} timed out") from exc
        finally:
            self._pending.pop(message["id"], None)

    async def aclose(self) -> None:
        """Close the connection and its stream (idempotent)."""
        self._closed = True
        if self._reader is not None:
            self._reader.cancel()
            with contextlib.suppress(BaseException):
                await self._reader
        with contextlib.suppress(Exception):
            await self._stream.aclose()
