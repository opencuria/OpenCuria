"""Stop a task: ask it once, and wait until it has ended."""

from __future__ import annotations

import asyncio
from weakref import WeakSet

_asked: WeakSet[asyncio.Task[object]] = WeakSet()


def cancel_once(task: asyncio.Task[object]) -> None:
    """Cancel *task* unless it has ended or was asked to stop before.

    A second cancellation would interrupt the clean-up that the first one began.
    ``task.cancelling()`` does not tell whether there was a first one: a timeout
    that has just expired inside the task counts there too, and the task goes on
    after it. Whoever asked nothing then would leave it running for good.
    """
    if task.done() or task in _asked:
        return
    _asked.add(task)
    task.cancel()


async def end_task(task: asyncio.Task[None]) -> None:
    """Stop *task* and return once it has ended; raise what it failed with.

    A cancellation of the caller meanwhile does not cut the end of *task* short
    and is raised after it. ``suppress(CancelledError)`` around ``await task``
    would take it for the one of *task*: the caller then goes on, and whoever
    waits for its end waits for good.
    """
    cancel_once(task)
    interrupted = False
    while not task.done():
        try:
            await asyncio.wait({task})
        except asyncio.CancelledError:
            interrupted = True
    if interrupted:
        raise asyncio.CancelledError
    if not task.cancelled():
        task.result()
