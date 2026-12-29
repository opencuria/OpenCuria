"""Helpers for the asyncio task that owns an engine run."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Coroutine
from typing import TypeVar

import structlog

from common.exceptions import ConflictError

log = structlog.get_logger(__name__)

_T = TypeVar("_T")

#: Seconds a last step of a turn is repeated while the workspace or the database
#: does not answer.
PATIENCE_SECONDS = 60.0
RETRY_SECONDS = 2.0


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


async def insist(step: Callable[[], Awaitable[None]]) -> None:
    """Repeat *step* while the workspace or the database is away for a moment.

    Raises:
        Exception: What *step* failed with in the end.
    """
    clock = asyncio.get_running_loop().time
    deadline = clock() + PATIENCE_SECONDS
    while True:
        try:
            await step()
        except ConflictError:
            raise  # The run or its account is no longer this worker's to use.
        except Exception:
            if clock() >= deadline:
                raise
            log.warning("engine_step_repeated", exc_info=True, secret_safe=True)
            await asyncio.sleep(RETRY_SECONDS)
        else:
            return
