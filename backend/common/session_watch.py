"""Close live connections when their login session or their access ends.

Requests check both each time, but a WebSocket (Socket.IO, the desktop viewer, a
web preview, an app's backend) is authorized once, when it opens. Such a connection
reads again whether it lasts when a session or membership of its user ends or the
sharing of its workspace changes, in whichever API process that happens
(``common.wake_signals``), and every few minutes: a session also expires, and nobody
announces what an administrator changes in the database.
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
#: Reads whether the session and the access of a connection still last.
Lasts = Callable[[], Awaitable[bool]]

#: WebSocket close code of a connection that lasts no longer (application range).
SESSION_ENDED_CLOSE_CODE = 4401
#: How often a connection reads whether it lasts without a signal.
READ_SECONDS = 300.0
#: The same after a read that failed: the database is away.
RETRY_SECONDS = 5.0


def announce_ended_session(user_id: int) -> None:
    """Let the connections of a user read whether they last.

    Call it after the commit that ended a session or a membership.
    """
    wake_signals().notify(_user_signal(user_id))


def announce_changed_sharing(workspace_id: str) -> None:
    """Let the connections into a workspace read their access, after the commit."""
    wake_signals().notify(_workspace_signal(workspace_id))


def _user_signal(user_id: int) -> str:
    return f"sessions:{user_id}"


def _workspace_signal(workspace_id: str) -> str:
    return f"sharing:{workspace_id}"


class SessionWatch:
    """Watches whether one open connection of a user lasts."""

    def __init__(
        self,
        user_id: int,
        lasts: Lasts,
        on_end: Callable[[], Awaitable[None]],
        *,
        workspace_id: str | None = None,
    ) -> None:
        """Run *on_end* on the current event loop once the connection does not last.

        *workspace_id* names the one workspace the connection leads into.
        """
        self._ended = False
        signals = [_user_signal(user_id)]
        if workspace_id is not None:
            signals.append(_workspace_signal(workspace_id))
        self._task = asyncio.create_task(
            self._run(signals, lasts, on_end), name="session-watch"
        )

    def stop(self) -> None:
        """Stop watching: the connection closed, possibly because of the watch."""
        if not self._ended:
            self._task.cancel()

    async def _run(
        self, signals: list[str], lasts: Lasts, on_end: Callable[[], Awaitable[None]]
    ) -> None:
        wake = Wake()
        with contextlib.ExitStack() as listening:
            for signal in signals:
                listening.enter_context(wake_signals().listen(signal, wake))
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
    """Return how long a connection needs no read; None once it has to end."""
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
        """Close the WebSocket because it lasts no longer."""
        async with self._lock:
            if self._closed:
                return
            self._closed = True
            await self._send(self._close)


@contextlib.asynccontextmanager
async def closed_when_ended(
    user_id: int,
    lasts: Lasts,
    send: Callable[[M], Awaitable[None]],
    close: M,
    *,
    workspace_id: str,
) -> AsyncGenerator[Callable[[M], Awaitable[None]]]:
    """Yield a send for a WebSocket that sends *close* once it lasts no longer.

    *close* is the connection's ``websocket.close`` message, with
    ``SESSION_ENDED_CLOSE_CODE``; *workspace_id* is the workspace it leads into.
    """
    closing = ClosingSend(send, close)
    watch = SessionWatch(user_id, lasts, closing.close, workspace_id=workspace_id)
    try:
        yield closing
    finally:
        watch.stop()
