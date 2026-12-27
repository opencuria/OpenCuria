"""Tests for stopping tasks exactly once."""

from __future__ import annotations

import asyncio
import contextlib

import pytest

from common.task_stops import cancel_once, end_task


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


async def test_a_task_has_ended_once_its_stop_returns():
    cleaned = asyncio.Event()

    async def work() -> None:
        try:
            await asyncio.Event().wait()
        finally:
            await asyncio.sleep(0.01)
            cleaned.set()

    task = asyncio.create_task(work())
    await asyncio.sleep(0)
    await end_task(task)
    assert task.cancelled()
    assert cleaned.is_set()
    await end_task(task)


async def test_a_caller_cancelled_during_a_stop_ends_after_the_task():
    ending, may_end = asyncio.Event(), asyncio.Event()

    async def work() -> None:
        try:
            await asyncio.Event().wait()
        finally:
            ending.set()
            await may_end.wait()

    async def stop_and_go_on() -> None:
        await end_task(task)
        await asyncio.Event().wait()

    task = asyncio.create_task(work())
    await asyncio.sleep(0)
    caller = asyncio.create_task(stop_and_go_on())
    await ending.wait()
    caller.cancel()
    done, _ = await asyncio.wait({caller, task}, timeout=0.02)
    assert not done
    may_end.set()
    done, _ = await asyncio.wait({caller}, timeout=1)
    assert done
    assert caller.cancelled()
    assert task.done()


async def test_a_task_that_failed_hands_its_error_to_whoever_stops_it():
    async def work() -> None:
        raise RuntimeError("broken")

    task = asyncio.create_task(work())
    await asyncio.wait({task})
    with pytest.raises(RuntimeError, match="broken"):
        await end_task(task)
