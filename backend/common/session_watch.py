"""Close live connections when the login session they belong to ends.

Requests check their session each time, but a WebSocket (Socket.IO, the
desktop viewer, a web preview) is authenticated once, when it opens. Such a
connection watches its session here; ending the session closes it at once.
Sessions are opaque strings to this module (``apps.accounts`` names them).

Watchers are process-local. Browsers connect to the API process, which also
ends sessions (logout, password change, revocation), so it reaches every
connection; elsewhere a session still ends for every later request.
"""

from __future__ import annotations

import asyncio
import contextlib
import itertools
import threading
from collections.abc import (
    AsyncGenerator,
    Awaitable,
    Callable,
    Iterable,
    Mapping,
)
from dataclasses import dataclass
from typing import Generic, TypeVar

import structlog

logger = structlog.get_logger(__name__)

#: The ASGI messages a connection sends.
M = TypeVar("M", bound=Mapping[str, object])
#: What a watcher does when its session ends.
OnEnd = Callable[[], Awaitable[None]]

#: WebSocket close code of a connection whose session ended (application range).
SESSION_ENDED_CLOSE_CODE = 4401


@dataclass(frozen=True)
class _Watcher:
    loop: asyncio.AbstractEventLoop
    on_end: OnEnd


class SessionWatch:
    """Process-local watchers of sessions, keyed by session."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._ids = itertools.count()
        self._watchers: dict[str, dict[int, _Watcher]] = {}

    def watch(self, session: str, on_end: OnEnd) -> Callable[[], None]:
        """Run *on_end* on the current event loop once *session* ends.

        Returns the callable that stops watching; call it when the connection
        closes.
        """
        watcher = _Watcher(asyncio.get_running_loop(), on_end)
        key = next(self._ids)
        with self._lock:
            self._watchers.setdefault(session, {})[key] = watcher

        def unwatch() -> None:
            with self._lock:
                watchers = self._watchers.get(session)
                if watchers is None:
                    return
                watchers.pop(key, None)
                if not watchers:
                    del self._watchers[session]

        return unwatch

    def end(self, sessions: Iterable[str]) -> None:
        """Close every connection that watches one of *sessions*.

        Safe from any thread: each watcher runs on the loop it watched from.
        """
        with self._lock:
            ended = [
                watcher
                for session in sessions
                for watcher in self._watchers.pop(session, {}).values()
            ]
        for watcher in ended:
            if watcher.loop.is_closed():
                continue
            asyncio.run_coroutine_threadsafe(_run(watcher.on_end), watcher.loop)

    def watched(self, session: str) -> int:
        """How many connections watch *session*."""
        with self._lock:
            return len(self._watchers.get(session, {}))


async def _run(on_end: OnEnd) -> None:
    """Run a watcher; a connection that cannot close is logged, never raised."""
    try:
        await on_end()
    except Exception:
        logger.warning("session_watch_close_failed", exc_info=True, secret_safe=True)


class ClosingSend(Generic[M]):
    """The send of a WebSocket that a watcher can close from another task.

    Once closed, later messages of the proxy are dropped: the browser is gone.
    """

    def __init__(self, send: Callable[[M], Awaitable[None]], close: M) -> None:
        self._send = send
        self._close = close
        self._lock = asyncio.Lock()
        self._closed = False

    async def __call__(self, message: M) -> None:
        """Send *message* unless the WebSocket is closed."""
        async with self._lock:
            if self._closed:
                return
            if message.get("type") == "websocket.close":
                self._closed = True
            await self._send(message)

    async def close(self) -> None:
        """Close the WebSocket because its session ended."""
        async with self._lock:
            if self._closed:
                return
            self._closed = True
            await self._send(self._close)


@contextlib.asynccontextmanager
async def closed_when_ended(
    session: str, send: Callable[[M], Awaitable[None]], close: M
) -> AsyncGenerator[Callable[[M], Awaitable[None]]]:
    """Yield a send for a WebSocket that sends *close* once *session* ends.

    *close* is the connection's ``websocket.close`` message, with
    ``SESSION_ENDED_CLOSE_CODE``.
    """
    closing = ClosingSend(send, close)
    unwatch = SESSION_WATCH.watch(session, closing.close)
    try:
        yield closing
    finally:
        unwatch()


#: The watchers of this process.
SESSION_WATCH = SessionWatch()
