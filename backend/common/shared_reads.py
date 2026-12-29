"""Let concurrent callers share one read without anyone seeing older state."""

from __future__ import annotations

import asyncio
import contextvars
from collections.abc import Awaitable, Callable, Coroutine, Hashable
from typing import Any, Generic, TypeVar

from asgiref.sync import AsyncToSync

KeyT = TypeVar("KeyT", bound=Hashable)
ValueT = TypeVar("ValueT")

_Slot = tuple[asyncio.AbstractEventLoop, KeyT]


def start_shared(work: Coroutine[Any, Any, ValueT]) -> asyncio.Task[ValueT]:
    """Run *work* for callers that may be gone before it ends.

    In the context of one of them, ``sync_to_async`` would use the thread of
    its request and fail for all of them once that request is gone. A failure
    nobody waits for any more is dropped.
    """
    task = asyncio.create_task(work, context=contextvars.Context())
    task.add_done_callback(_retrieve_failure)
    return task


def _retrieve_failure(task: asyncio.Task[Any]) -> None:
    if not task.cancelled():
        task.exception()


class SharedReads(Generic[KeyT, ValueT]):
    """Reads per key: at most one runs, and one more waits for it.

    Every caller gets the result of a read that started after it asked, so a
    burst of equal checks (a page loading its files) costs two reads instead
    of one each, while a revoked permission or a stopped workspace counts for
    the very next request, as with a read of its own. Nothing is cached.

    Callers on different event loops never share, and neither do those below
    ``async_to_sync`` (as Django's views are): the thread that waits for them
    has to do their database work. The value is shared: callers must not
    change it.
    """

    def __init__(self, read: Callable[[KeyT], Awaitable[ValueT]]) -> None:
        """Share the calls of *read*, which gets the key."""
        self._read = read
        self._running: dict[_Slot[KeyT], asyncio.Task[ValueT]] = {}
        self._waiting: dict[_Slot[KeyT], asyncio.Task[ValueT]] = {}

    async def __call__(self, key: KeyT) -> ValueT:
        """Return what a read of *key* that starts from now on returns."""
        if getattr(AsyncToSync.executors, "current", None) is not None:
            return await self._read(key)
        slot = (asyncio.get_running_loop(), key)
        running = self._running.get(slot)
        task = self._waiting.get(slot)
        if running is None:
            task = self._running[slot] = start_shared(self._run(slot))
        elif task is None:
            task = self._waiting[slot] = start_shared(self._run(slot, running))
        # A caller that gives up must not take the read away from the others.
        return await asyncio.shield(task)

    async def _run(
        self, slot: _Slot[KeyT], after: asyncio.Task[ValueT] | None = None
    ) -> ValueT:
        """Read once *after* ended; until the read starts, callers may join."""
        try:
            if after is not None:
                try:
                    await asyncio.wait({after})
                finally:
                    self._running[slot] = self._waiting.pop(slot)
            return await self._read(slot[1])
        finally:
            if slot not in self._waiting:
                del self._running[slot]
