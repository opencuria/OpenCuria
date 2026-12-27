"""Ask a task to stop, once."""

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
