"""What became of the requests the backend may send again."""

from __future__ import annotations

import asyncio
import time
from collections import OrderedDict
from collections.abc import Awaitable, Callable, Iterable, Sequence
from dataclasses import dataclass
from typing import Any, Generic, NamedTuple, TypeVar

from src.generated import realtime_runner as protocol

P = TypeVar("P")

#: Seconds an unconfirmed reply is kept, and a request that is over stays known.
KEPT_SECONDS = 15 * 60.0
#: Bytes of all kept replies as they are sent; the oldest go first.
KEPT_BYTES = 64 * 1024 * 1024
#: Requests that are over and stay known at most.
KNOWN_REQUESTS = 10_000


@dataclass(frozen=True)
class Reply(Generic[P]):
    """The answer to a request."""

    event: protocol.RunnerToBackendEvent[P]
    payload: P
    #: Messages with content that go ahead of the answer.
    parts: Sequence[tuple[protocol.RunnerToBackendEvent[Any], Any]] = ()
    #: Called once nobody will ask for this reply again.
    taken: Callable[[], Awaitable[None]] | None = None

    def messages(self) -> list[tuple[protocol.RunnerToBackendEvent[Any], Any]]:
        """Return the messages of the reply in their order."""
        return [*self.parts, (self.event, self.payload)]


class _Kept(NamedTuple):
    reply: Reply[Any]
    size: int
    since: float


class RequestLedger:
    """Requests that run, wait for the backend to take their reply, or are over."""

    def __init__(self) -> None:
        self._running: dict[str, asyncio.Task[None]] = {}
        #: Oldest first, like the requests that are over.
        self._kept: OrderedDict[str, _Kept] = OrderedDict()
        self._kept_bytes = 0
        self._over: OrderedDict[str, float] = OrderedDict()

    def knows(self, request_id: str) -> bool:
        """Whether the request must not be taken up (again)."""
        return (
            request_id in self._running
            or request_id in self._kept
            or request_id in self._over
        )

    def reply(self, request_id: str) -> Reply[Any] | None:
        """Return the kept reply of a finished request."""
        kept = self._kept.get(request_id)
        return None if kept is None else kept.reply

    def replies(self) -> list[Reply[Any]]:
        """Return everything the backend has not confirmed, oldest first."""
        return [kept.reply for kept in self._kept.values()]

    def running(self) -> dict[str, asyncio.Task[None]]:
        """Return the tasks of the requests that run."""
        return dict(self._running)

    def begin(self, request_id: str, task: asyncio.Task[None]) -> None:
        """Note the task that runs a request until it is done."""

        def done(_task: asyncio.Task[None]) -> None:
            if self._running.get(request_id) is task:
                del self._running[request_id]

        self._running[request_id] = task
        task.add_done_callback(done)

    def finish(self, request_id: str, reply: Reply[Any], size: int) -> list[Reply[Any]]:
        """Keep the reply of a request; return those there is no room for."""
        self._kept[request_id] = _Kept(reply, size, time.monotonic())
        self._kept_bytes += size
        dropped: list[Reply[Any]] = []
        while self._kept_bytes > KEPT_BYTES:
            dropped.append(self._drop(next(iter(self._kept))))
        return dropped

    def acknowledge(self, request_ids: Iterable[str]) -> list[Reply[Any]]:
        """Drop the replies the backend has; return them."""
        taken = [each for each in request_ids if each in self._kept]
        for request_id in taken:
            self._bury(request_id)
        return [self._drop(request_id) for request_id in taken]

    def cancel(self, request_id: str) -> None:
        """Stop a request and drop its reply; nobody waits for it."""
        task = self._running.get(request_id)
        if task is not None:
            task.cancel()
        if request_id in self._kept:
            self._drop(request_id)
        self._bury(request_id)

    def expire(self) -> list[Reply[Any]]:
        """Forget what is too old; return the replies among it."""
        oldest = time.monotonic() - KEPT_SECONDS
        while self._over and next(iter(self._over.values())) < oldest:
            self._over.popitem(last=False)
        expired = [each for each, kept in self._kept.items() if kept.since < oldest]
        return [self._drop(request_id) for request_id in expired]

    def _drop(self, request_id: str) -> Reply[Any]:
        kept = self._kept.pop(request_id)
        self._kept_bytes -= kept.size
        return kept.reply

    def _bury(self, request_id: str) -> None:
        """Ignore copies of the request that are still under way."""
        self._over[request_id] = time.monotonic()
        self._over.move_to_end(request_id)
        if len(self._over) > KNOWN_REQUESTS:
            self._over.popitem(last=False)
