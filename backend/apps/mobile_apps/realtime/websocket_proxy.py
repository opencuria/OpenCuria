"""Forward WebSocket connections to a process inside a workspace (wsproto)."""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import AsyncIterator

import structlog
from wsproto import ConnectionType, WSConnection
from wsproto.events import (
    AcceptConnection,
    BytesMessage,
    CloseConnection,
    Event,
    Ping,
    RejectConnection,
    RejectData,
    Request,
    TextMessage,
)
from wsproto.utilities import ProtocolError

from apps.harness.access.base import StreamClosedError, WorkspaceByteStream
from apps.mobile_apps.realtime.proxy import (
    HEAD_TIMEOUT,
    MAX_CHUNK,
    ASGIMessage,
    ASGIReceive,
    ASGISend,
    Upstream,
    UpstreamError,
    downstream_headers,
    upstream_headers,
)

log = structlog.get_logger(__name__)


class _UpstreamSocket:
    """A wsproto client connection over a workspace byte stream."""

    def __init__(self, stream: WorkspaceByteStream) -> None:
        self.stream = stream
        self.ws = WSConnection(ConnectionType.CLIENT)
        # Both directions send (messages, pongs, closes); a frame's chunks
        # must not interleave with another frame's.
        self._sending = asyncio.Lock()

    async def send(self, event: Event) -> None:
        """Send one protocol event; a frame's chunks never interleave."""
        async with self._sending:
            data = self.ws.send(event)
            for start in range(0, len(data), MAX_CHUNK):
                await self.stream.send(data[start : start + MAX_CHUNK])

    async def events(self) -> AsyncIterator[Event]:
        """Protocol events until the stream ends."""
        while True:
            chunk = await self.stream.receive()
            self.ws.receive_data(chunk or None)
            for event in self.ws.events():
                yield event
            if not chunk:
                return


def _handshake_headers(
    headers: list[tuple[bytes, bytes]], upstream: Upstream
) -> list[tuple[bytes, bytes]]:
    # wsproto writes Host, Upgrade, Connection and Sec-WebSocket-* itself.
    forwarded, _ = upstream_headers(headers, upstream)
    return [(k, v) for k, v in forwarded if k not in (b"host", b"content-length")]


async def forward_websocket(
    scope: ASGIMessage,
    receive: ASGIReceive,
    send: ASGISend,
    upstream: Upstream,
    path: str,
) -> None:
    """Bridge an app WebSocket to the process's WebSocket endpoint.

    The caller has already received ``websocket.connect``.

    Raises:
        UpstreamError: When the process could not be reached before the
            handshake completed (the caller rejects the socket).
    """
    query = scope.get("query_string", b"").decode("latin-1")
    try:
        socket = _UpstreamSocket(await upstream.open_stream())
    except (RuntimeError, OSError, TimeoutError) as exc:
        raise UpstreamError(str(exc)) from exc
    try:
        await socket.send(
            Request(
                host=f"localhost:{upstream.port}",
                target=path + (f"?{query}" if query else ""),
                subprotocols=list(scope.get("subprotocols", [])),
                extra_headers=_handshake_headers(
                    list(scope.get("headers", [])), upstream
                ),
            )
        )
        events = socket.events()
        accepted = await asyncio.wait_for(
            _handshake(events, send, scope, upstream), HEAD_TIMEOUT
        )
        if accepted:
            await _bridge(socket, events, receive, send)
    except (RuntimeError, OSError, TimeoutError, ProtocolError) as exc:
        # ProtocolError: the stream ended or the process answered something
        # other than a WebSocket handshake.
        raise UpstreamError(str(exc) or "The process closed the connection.") from exc
    finally:
        with contextlib.suppress(Exception):
            await socket.stream.aclose()


async def _handshake(
    events: AsyncIterator[Event], send: ASGISend, scope: ASGIMessage, upstream: Upstream
) -> bool:
    """Complete the handshake toward the app with the process's answer."""
    reject: RejectConnection | None = None
    body = b""
    async for event in events:
        if isinstance(event, AcceptConnection):
            await send(
                {
                    "type": "websocket.accept",
                    "subprotocol": event.subprotocol,
                    "headers": [
                        (k, v)
                        for k, v in downstream_headers(
                            list(event.extra_headers), upstream
                        )
                        if k == b"set-cookie"
                    ],
                }
            )
            return True
        if isinstance(event, RejectConnection):
            reject = event
            if not event.has_body:
                break
        elif isinstance(event, RejectData):
            body += event.data
            if event.body_finished:
                break
    if reject is None:
        raise StreamClosedError("The process closed the connection.")
    if "websocket.http.response" in scope.get("extensions", {}):
        await send(
            {
                "type": "websocket.http.response.start",
                "status": reject.status_code,
                "headers": downstream_headers(list(reject.headers), upstream),
            }
        )
        await send({"type": "websocket.http.response.body", "body": body})
    else:
        await send({"type": "websocket.close", "code": 1008})
    return False


async def _relay_from_app(socket: _UpstreamSocket, receive: ASGIReceive) -> None:
    """Send the app's messages to the process until the app disconnects."""
    while True:
        message = await receive()
        if message["type"] == "websocket.disconnect":
            with contextlib.suppress(Exception):
                await socket.send(CloseConnection(code=message.get("code", 1000)))
            return
        if message.get("text") is not None:
            await socket.send(TextMessage(data=message["text"]))
        elif message.get("bytes") is not None:
            await socket.send(BytesMessage(data=message["bytes"]))


class _ProcessRelay:
    """Send the process's messages to the app; remember how it closed."""

    def __init__(self, socket: _UpstreamSocket, send: ASGISend) -> None:
        self.socket = socket
        self.send = send
        # Without a close frame the process went away (e.g. it was restarted).
        self.close_code = 1001
        self._text: list[str] = []
        self._data: list[bytes] = []

    async def run(self, events: AsyncIterator[Event]) -> None:
        """Relay until the process closes or its stream ends."""
        async for event in events:
            if isinstance(event, CloseConnection):
                self.close_code = event.code
                with contextlib.suppress(Exception):
                    await self.socket.send(event.response())
                return
            await self._relay(event)

    async def _relay(self, event: Event) -> None:
        if isinstance(event, TextMessage):
            self._text.append(event.data)
            if event.message_finished:
                await self.send({"type": "websocket.send", "text": "".join(self._text)})
                self._text.clear()
        elif isinstance(event, BytesMessage):
            self._data.append(bytes(event.data))
            if event.message_finished:
                await self.send(
                    {"type": "websocket.send", "bytes": b"".join(self._data)}
                )
                self._data.clear()
        elif isinstance(event, Ping):
            await self.socket.send(event.response())


async def _bridge(
    socket: _UpstreamSocket,
    events: AsyncIterator[Event],
    receive: ASGIReceive,
    send: ASGISend,
) -> None:
    """Relay messages both ways until either side closes."""
    process = _ProcessRelay(socket, send)
    tasks = {
        asyncio.create_task(_relay_from_app(socket, receive)),
        asyncio.create_task(process.run(events)),
    }
    try:
        await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
    # 1005 (a close frame without code) and 1006 (no close frame: the process
    # went away, e.g. it was restarted) cannot be sent.
    code = {1005: 1000, 1006: 1001}.get(process.close_code, process.close_code)
    with contextlib.suppress(Exception):
        await send({"type": "websocket.close", "code": code})
