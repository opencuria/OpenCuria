"""Helpers for the asyncio task that owns an engine run."""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Coroutine
from typing import TypeVar

_T = TypeVar("_T")


def cancel_current_task() -> Callable[[], None] | None:
    """Return a callback cancelling the calling task (None outside a task).

    Runner leases call it when they lose their renewal, so the run that owns
    the lease stops instead of acting without it.
    """
    task = asyncio.current_task()
    if task is None:
        return None

    def cancel() -> None:
        task.cancel()

    return cancel


async def finish_shielded(
    cleanup: Coroutine[object, object, _T], *, propagate_cancel: bool = False
) -> _T:
    """Join one bounded cleanup task despite repeated outer cancellation."""
    task = asyncio.create_task(cleanup)
    cancelled = False
    while not task.done():
        try:
            await asyncio.shield(task)
        except asyncio.CancelledError:
            cancelled = True
            continue
    result = task.result()
    if cancelled and propagate_cancel:
        raise asyncio.CancelledError()
    return result
