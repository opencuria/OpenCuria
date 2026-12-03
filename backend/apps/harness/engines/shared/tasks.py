"""Helpers for the asyncio task that owns an engine run."""

from __future__ import annotations

import asyncio
from collections.abc import Callable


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
