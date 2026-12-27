"""Close live connections when the login session they belong to ends.

Requests check their session each time, but a WebSocket (Socket.IO, the desktop
viewer, a web preview) is authenticated once, when it opens. Such a connection reads
its session again when one of its user's sessions ends, in whichever API process that
happens (``common.wake_signals``), and every few minutes: a session also expires, and
nobody announces what an administrator changes in the database.
"""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import AsyncGenerator, Awaitable, Callable, Mapping
from typing import Generic, TypeVar

import structlog

from common.wake_signals import Wake, wake_signals

logger = structlog.get_logger(__name__)

#: The ASGI messages a connection sends.
M = TypeVar("M", bound=Mapping[str, object])
#: Reads whether the session of a connection still lasts.
Lasts = Callable[[], Awaitable[bool]]

#: WebSocket close code of a connection whose session ended (application range).
SESSION_ENDED_CLOSE_CODE = 4401
#: How often a connection reads its session without a signal.
READ_SECONDS = 300.0
#: The same after a read that failed: the database is away.
RETRY_SECONDS = 5.0


def announce_ended_session(user_id: int) -> None:
    """Let the connections of a user read their sessions; call it after the commit."""
    wake_signals().notify(_signal(user_id))


def _signal(user_id: int) -> str:
    return f"sessions:{user_id}"


class SessionWatch:
    """Watches the session of one open connection of a user."""

    def __init__(
        self, user_id: int, lasts: Lasts, on_end: Callable[[], Awaitable[None]]
    ) -> None:
        """Run *on_end* on the current event loop once the session does not last."""
        self._ended = False
        self._task = asyncio.create_task(
            self._run(user_id, lasts, on_end), name="session-watch"
        )

    def stop(self) -> None:
        """Stop watching: the connection closed, possibly because of the watch."""
        if not self._ended:
            self._task.cancel()

    async def _run(
        self, user_id: int, lasts: Lasts, on_end: Callable[[], Awaitable[None]]
    ) -> None:
        wake = Wake()
        with wake_signals().listen(_signal(user_id), wake):
            # The first read finds a session that ended while the connection opened.
            while (pause := await _pause(lasts)) is not None:
                await wake.wait(pause)
        self._ended = True
        try:
            await on_end()
        except Exception:
            logger.warning(
                "session_watch_close_failed", exc_info=True, secret_safe=True
            )


async def _pause(lasts: Lasts) -> float | None:
    """Return how long a session needs no read; None once it ended."""
    try:
        return READ_SECONDS if await lasts() else None
    except Exception:
        logger.warning("session_watch_read_failed", exc_info=True, secret_safe=True)
        return RETRY_SECONDS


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
    user_id: int, lasts: Lasts, send: Callable[[M], Awaitable[None]], close: M
) -> AsyncGenerator[Callable[[M], Awaitable[None]]]:
    """Yield a send for a WebSocket that sends *close* once its session ends.

    *close* is the connection's ``websocket.close`` message, with
    ``SESSION_ENDED_CLOSE_CODE``.
    """
    closing = ClosingSend(send, close)
    watch = SessionWatch(user_id, lasts, closing.close)
    try:
        yield closing
    finally:
        watch.stop()
