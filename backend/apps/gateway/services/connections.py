"""The gateway's HTTP connections into one workspace: how many, and reuse.

Every connection is a runner stream, of which a workspace has a bounded
number. Requests wait in order for a free one. A connection that finished a
request cleanly (``apps.gateway.http1``) serves the next waiting request with
the same key, or stays open for a moment for one that is about to come: a
page loads its files in waves. It never serves another key, and gives way to
a waiting request that needs its place.

Some servers tie a worker to every open connection. A reused connection must
not keep such a worker from others: while a request waits long for its answer
(from any server of the workspace: it may call another one for it), unused
connections close and finished ones are not reused. None is reused for long.
"""

from __future__ import annotations

import asyncio
import contextlib
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import NamedTuple

from typing_extensions import override

from apps.gateway.http1 import KeptStream, StreamOpener
from apps.harness.access.base import WorkspaceByteStream

#: HTTP connections per workspace. A connection that runs a process in the
#: workspace takes a session agents' MCP servers need too, so the gateway
#: keeps to a small share; direct ones cost next to nothing.
RELAYED_CONNECTIONS = 6
DIRECT_CONNECTIONS = 24
#: How long an HTTP request waits for a free connection.
CONNECTION_WAIT_SECONDS = 30.0
#: How long an unused connection stays open: no longer than servers wait for
#: a next request (gunicorn 2 s, Node.js and uvicorn 5 s).
KEEP_ALIVE_SECONDS = 2.0
#: How long after its opening a connection may still take a next request, so
#: that a polling page does not hold a worker of the server forever.
REUSE_SECONDS = 5.0
#: How long a request may stay without an answer before unused connections
#: close: it may be waiting for the worker one of them holds.
ANSWER_SECONDS = 0.25


class NoFreeConnectionError(Exception):
    """Every connection of the workspace stayed busy for too long."""


class ConnectionKey(NamedTuple):
    """Whom and what a connection serves; only equal keys share one."""

    user_id: int
    pid: int
    port: int


class CountedStream(WorkspaceByteStream):
    """A connection that gives its place back once it is closed."""

    #: Whether its request has been waiting long for an answer.
    overdue: bool = False

    def __init__(
        self,
        stream: WorkspaceByteStream,
        pool: WorkspaceConnections,
        release: Callable[[], None],
    ) -> None:
        super().__init__(stream.workspace_id, stream.connection_id)
        self._stream = stream
        self._pool = pool
        self._release: Callable[[], None] | None = release

    @property
    @override
    def direct(self) -> bool:
        return self._stream.direct

    @property
    @override
    def idle(self) -> bool:
        return self._stream.idle

    @override
    async def receive(self) -> bytes:
        data = await self._stream.receive()
        self._pool.answered(self)
        return data

    @override
    async def send(self, data: bytes) -> None:
        await self._stream.send(data)

    @override
    async def send_eof(self) -> None:
        await self._stream.send_eof()

    @override
    async def aclose(self) -> None:
        try:
            await self._stream.aclose()
        finally:
            self._pool.answered(self)
            release, self._release = self._release, None
            if release is not None:
                release()

    @override
    async def wait_closed(self) -> int | None:
        return await self._stream.wait_closed()


class _Connection(CountedStream, KeptStream):
    """A connection for HTTP requests, which the next one may use again."""

    def __init__(
        self,
        stream: WorkspaceByteStream,
        pool: WorkspaceConnections,
        key: ConnectionKey,
    ) -> None:
        super().__init__(stream, pool, pool.release)
        self.key = key
        self._reusable_until = asyncio.get_running_loop().time() + REUSE_SECONDS

    @property
    def reusable(self) -> bool:
        return asyncio.get_running_loop().time() < self._reusable_until

    @override
    def keep(self) -> None:
        self._pool.keep(self)


@dataclass(eq=False)
class _Waiter:
    """A request waiting for a connection of its key, or for a free place."""

    #: None for requests that need a new connection.
    key: ConnectionKey | None
    #: A kept connection, or None for a place to open one.
    turn: asyncio.Future[_Connection | None] = field(
        default_factory=lambda: asyncio.get_running_loop().create_future()
    )


class WorkspaceConnections:
    """The connections of one workspace; used from one event loop.

    Places, order and reuse concern HTTP requests. Others (WebSockets, probes)
    are not counted, but wait for the same workers (:meth:`watch`).
    """

    def __init__(self) -> None:
        self._limit = RELAYED_CONNECTIONS
        self._open = 0
        #: Unused connections, oldest first, with the timer that closes them.
        self._idle: dict[_Connection, asyncio.TimerHandle] = {}
        #: Connections whose request has no answer yet, with the timer that
        #: calls them overdue.
        self._unanswered: dict[CountedStream, asyncio.TimerHandle] = {}
        self._waiting: deque[_Waiter] = deque()
        self._closing: set[asyncio.Task[None]] = set()

    async def connect(
        self, key: ConnectionKey, open_stream: StreamOpener, *, reuse: bool
    ) -> KeptStream:
        """Return a connection for *key*: with *reuse* a kept one if there is.

        Raises:
            NoFreeConnectionError: When none got free in time.
        """
        kept = self._take_idle(key) if reuse else None
        if kept is None:
            kept = await self._place(key if reuse else None)
        if kept is not None:
            kept.reused = True
            self._expect_answer(kept)
            return kept
        try:
            stream = await open_stream()
        except BaseException:
            self.release()
            raise
        self._limit = DIRECT_CONNECTIONS if stream.direct else RELAYED_CONNECTIONS
        self._admit()
        connection = _Connection(stream, self, key)
        self._expect_answer(connection)
        return connection

    def watch(
        self,
        stream: WorkspaceByteStream,
        release: Callable[[], None] = lambda: None,
    ) -> WorkspaceByteStream:
        """Return a new connection of another kind; call *release* at its end."""
        connection = CountedStream(stream, self, release)
        self._expect_answer(connection)
        return connection

    def answered(self, connection: CountedStream) -> None:
        """Note that a connection got (or no longer needs) its answer."""
        overdue = self._unanswered.pop(connection, None)
        if overdue is not None:
            overdue.cancel()

    def keep(self, connection: _Connection) -> None:
        """Give a cleanly finished connection to the next request of its key."""
        waiter = self._next_waiter()
        if not connection.reusable or any(c.overdue for c in self._unanswered):
            self._close(connection)  # Others may need its worker.
        elif waiter is not None and waiter.key == connection.key:
            self._waiting.popleft()
            waiter.turn.set_result(connection)
        elif waiter is not None:
            self._close(connection)  # Its place is the waiting request's.
        else:
            self._idle[connection] = asyncio.get_running_loop().call_later(
                KEEP_ALIVE_SECONDS, self._expire, connection
            )

    def release(self) -> None:
        """Count a closed connection and let the next request open one."""
        self._open -= 1
        self._admit()

    # -- Steps ------------------------------------------------------------

    def _take_idle(self, key: ConnectionKey) -> _Connection | None:
        """Return the last used idle connection of *key* that is still open."""
        for connection in [c for c in reversed(self._idle) if c.key == key]:
            self._idle.pop(connection).cancel()
            if connection.idle:
                return connection
            self._close(connection)
        return None

    async def _place(self, key: ConnectionKey | None) -> _Connection | None:
        """Wait for a place (None) or a kept connection of *key*, in order."""
        if self._open < self._limit and self._next_waiter() is None:
            self._open += 1
            return None
        if self._idle:
            oldest = next(iter(self._idle))
            self._idle.pop(oldest).cancel()
            self._close(oldest)
        waiter = _Waiter(key)
        self._waiting.append(waiter)
        try:
            async with asyncio.timeout(CONNECTION_WAIT_SECONDS):
                return await waiter.turn
        except BaseException as exc:
            if waiter in self._waiting:
                self._waiting.remove(waiter)
            elif not waiter.turn.cancelled():
                self._pass_on(waiter.turn.result())  # Its turn came too late.
            if isinstance(exc, TimeoutError):
                raise NoFreeConnectionError from exc
            raise

    def _pass_on(self, turn: _Connection | None) -> None:
        if turn is None:
            self.release()
        else:
            self.keep(turn)

    def _admit(self) -> None:
        """Let waiting requests open connections while there are places."""
        while self._open < self._limit:
            waiter = self._next_waiter()
            if waiter is None:
                return
            self._waiting.popleft()
            self._open += 1
            waiter.turn.set_result(None)

    def _next_waiter(self) -> _Waiter | None:
        """Return the first request still waiting; it stays in the queue."""
        while self._waiting and self._waiting[0].turn.done():
            self._waiting.popleft()  # It gave up.
        return self._waiting[0] if self._waiting else None

    def _expect_answer(self, connection: CountedStream) -> None:
        connection.overdue = False
        self._unanswered[connection] = asyncio.get_running_loop().call_later(
            ANSWER_SECONDS, self._free_worker, connection
        )

    def _free_worker(self, overdue: CountedStream) -> None:
        """Close the unused connections *overdue* may be waiting for."""
        overdue.overdue = True
        for connection, expiry in self._idle.items():
            expiry.cancel()
            self._close(connection)
        self._idle.clear()

    def _expire(self, connection: _Connection) -> None:
        if self._idle.pop(connection, None) is not None:
            self._close(connection)

    def _close(self, connection: _Connection) -> None:
        """Close a connection no request uses, in the background."""

        async def close() -> None:
            with contextlib.suppress(Exception):
                await connection.aclose()

        closing = asyncio.create_task(close())
        self._closing.add(closing)
        closing.add_done_callback(self._closing.discard)
