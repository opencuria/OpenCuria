"""Tests for stopping tasks exactly once."""

from __future__ import annotations

import asyncio
import contextlib

from common.task_stops import cancel_once


async def test_a_task_is_interrupted_only_once():
    cleaned = asyncio.Event()

    async def work() -> None:
        try:
            await asyncio.Event().wait()
        finally:
            await asyncio.sleep(0.01)
            cleaned.set()

    task = asyncio.create_task(work())
    await asyncio.sleep(0)
    cancel_once(task)
    await asyncio.sleep(0)
    cancel_once(task)
    await asyncio.wait({task})
    assert task.cancelled()
    assert cleaned.is_set()
    cancel_once(task)


async def test_a_timeout_that_expires_at_that_moment_does_not_hide_the_stop():
    async def work() -> None:
        with contextlib.suppress(TimeoutError):
            async with asyncio.timeout(0):
                await asyncio.Event().wait()
        await asyncio.Event().wait()

    task = asyncio.create_task(work())
    await asyncio.sleep(0)  # It enters the timeout,
    await asyncio.sleep(0)  # which expires and has not woken it yet.
    assert task.cancelling()
    cancel_once(task)
    ended, _ = await asyncio.wait({task}, timeout=1)
    assert ended
    assert task.cancelled()
