"""Writes a run must not lose to a stop that comes meanwhile."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from typing import TypeVar

import anyio

_Result = TypeVar("_Result")


async def commit_durably(
    operation: Awaitable[_Result],
    capture: Callable[[_Result], None],
) -> _Result:
    """Join a write and capture its identity before propagating cancellation.

    A cancelled waiter cannot roll back a database thread. The capture runs
    synchronously on this loop once the outcome is known, so whoever cleans up
    always sees committed rows/holders/ownership. A simultaneous
    write failure remains the cause of the caller's cancellation.
    """
    task = asyncio.ensure_future(operation)
    cancelled: asyncio.CancelledError | None = None
    with anyio.CancelScope(shield=True):
        while not task.done():
            try:
                await asyncio.wait({task})
            except asyncio.CancelledError as exc:
                cancelled = cancelled or exc
    try:
        result = task.result()
        capture(result)
    except BaseException as exc:
        if cancelled is not None:
            raise cancelled from exc
        raise
    if cancelled is not None:
        raise cancelled
    return result
