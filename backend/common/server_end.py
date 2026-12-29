"""The end of the API process: its clients hear of it before their connections end.

Uvicorn stops in order: it takes no new connections, closes the WebSockets and gives
running requests time. But it starts with the connections and only then ends the
lifespan, so the process has to act on the signal itself (:func:`announce_end`).

What waits on purpose must not use up the time of real work: waiting calls look at
``server_end.has_begun``, and :class:`EndingEventStreams` ends endless streams.
"""

from __future__ import annotations

import asyncio
import signal
from collections.abc import Awaitable, Callable, Iterable, Mapping
from types import FrameType
from typing import Any

import structlog

logger = structlog.get_logger(__name__)

#: Longest the clients' notice may take; the end does not wait for more.
ANNOUNCE_SECONDS = 3.0

#: ASGI, as the mounted apps type it differently.
_Message = Mapping[str, Any]
_Receive = Callable[[], Awaitable[Any]]
_Send = Callable[[Any], Awaitable[None]]
_App = Callable[..., Awaitable[None]]


class ServerEnd:
    """Whether this process is about to stop serving."""

    def __init__(self) -> None:
        """Start as a process that serves."""
        self.has_begun = False
        self._watchers: dict[object, Callable[[], None]] = {}

    def watch(self, on_begin: Callable[[], None]) -> Callable[[], None]:
        """Call *on_begin* when the end begins; return what stops watching."""
        key = object()
        self._watchers[key] = on_begin

        def unwatch() -> None:
            self._watchers.pop(key, None)

        return unwatch

    def begin(self) -> None:
        """Tell everybody who watches; called on the server's event loop."""
        self.has_begun = True
        for on_begin in list(self._watchers.values()):
            on_begin()


server_end = ServerEnd()


def announce_end(announce: Callable[[], Awaitable[None]]) -> Callable[[], None]:
    """Run *announce* on SIGTERM before the server that installed a handler stops.

    Return the callable that gives the signal back. Without a handler of the server
    (another program than Uvicorn) nothing changes.
    """
    loop = asyncio.get_running_loop()
    stop = signal.getsignal(signal.SIGTERM)
    if not callable(stop):
        return lambda: None
    announcements: set[asyncio.Task[None]] = set()

    def on_signal() -> None:
        if server_end.has_begun:
            # Asked twice: no more patience.
            stop(signal.SIGTERM, None)
            return
        server_end.begin()
        task = loop.create_task(_announce_and_stop(announce, stop))
        announcements.add(task)
        task.add_done_callback(announcements.discard)

    loop.add_signal_handler(signal.SIGTERM, on_signal)

    def give_back() -> None:
        loop.remove_signal_handler(signal.SIGTERM)
        signal.signal(signal.SIGTERM, stop)

    return give_back


async def _announce_and_stop(
    announce: Callable[[], Awaitable[None]],
    stop: Callable[[int, FrameType | None], Any],
) -> None:
    logger.info("server_ending")
    try:
        async with asyncio.timeout(ANNOUNCE_SECONDS):
            await announce()
    except Exception:
        # Clients that were not told find out when their connection ends.
        logger.warning("server_end_not_announced", exc_info=True, secret_safe=True)
    finally:
        stop(signal.SIGTERM, None)


def _is_event_stream(headers: Iterable[tuple[bytes, bytes]]) -> bool:
    return any(
        name.lower() == b"content-type"
        and value.lower().startswith(b"text/event-stream")
        for name, value in headers
    )


class EndingEventStreams:
    """An app whose event streams end when the server does; clients reconnect.

    To the app it looks as if the client left, so it cleans up as it always does.
    Every other response, a download for example, gets the time to finish.
    """

    def __init__(self, app: _App) -> None:
        """Serve *app*."""
        self._app = app

    async def __call__(self, scope: _Message, receive: _Receive, send: _Send) -> None:
        """Serve one request or connection."""
        if scope["type"] != "http":
            await self._app(scope, receive, send)
            return
        exchange = _Exchange(receive, send)
        unwatch = server_end.watch(exchange.end)
        try:
            await self._app(scope, exchange.receive, exchange.send)
        finally:
            unwatch()
        await exchange.finish()


class _Exchange:
    """One request whose response may turn out to be an event stream."""

    def __init__(self, receive: _Receive, send: _Send) -> None:
        self._receive = receive
        self._send = send
        self._ended: asyncio.Future[None] = asyncio.get_running_loop().create_future()
        self._has_request = False
        self._is_stream = False
        self._is_complete = False

    def end(self) -> None:
        """End the response if it is an event stream."""
        if self._is_stream and not self._ended.done():
            self._ended.set_result(None)

    async def send(self, message: _Message) -> None:
        """Pass the app's answer on."""
        if message["type"] == "http.response.start":
            self._is_stream = _is_event_stream(message.get("headers", ()))
            if server_end.has_begun:
                self.end()
        elif message["type"] == "http.response.body":
            self._is_complete = not message.get("more_body", False)
        await self._send(message)

    async def receive(self) -> _Message:
        """Pass the request on, then wait until the client leaves or the end."""
        if not self._has_request:
            message: _Message = await self._receive()
            self._has_request = not message.get("more_body", False)
            return message
        leaving = asyncio.ensure_future(self._receive())
        try:
            await asyncio.wait(
                {leaving, self._ended}, return_when=asyncio.FIRST_COMPLETED
            )
            return leaving.result() if leaving.done() else {"type": "http.disconnect"}
        finally:
            leaving.cancel()

    async def finish(self) -> None:
        """Complete a stream that was ended here; the connection stays valid."""
        if self._ended.done() and not self._is_complete:
            await self._send({"type": "http.response.body", "body": b""})
