"""Engine run tasks: lease-loss cancellation and shielded cleanup."""

from __future__ import annotations

import asyncio

import pytest

from apps.harness.engines.shared import tasks
from apps.harness.engines.shared.tasks import (
    cancel_current_task,
    finish_shielded,
    insist,
)
from common.exceptions import ConflictError


async def test_loop_callbacks_outside_a_task_have_nothing_to_cancel():
    answers: list[object] = []
    called = asyncio.Event()

    def callback() -> None:
        answers.append(cancel_current_task())
        called.set()

    asyncio.get_running_loop().call_soon(callback)
    await called.wait()
    assert answers == [None]


async def test_the_callback_cancels_the_task_that_asked_for_it():
    started = asyncio.Event()
    callbacks = []

    async def run() -> None:
        callback = cancel_current_task()
        callbacks.append(callback)
        started.set()
        await asyncio.sleep(10)

    task = asyncio.ensure_future(run())
    await started.wait()
    callbacks[0]()
    with pytest.raises(asyncio.CancelledError):
        await task


async def test_cleanup_finishes_despite_repeated_outer_cancellation():
    release = asyncio.Event()

    async def cleanup() -> str:
        await release.wait()
        return "released"

    outer = asyncio.ensure_future(finish_shielded(cleanup()))
    for _ in range(3):
        await asyncio.sleep(0)
        outer.cancel()
    release.set()
    assert await outer == "released"


async def test_a_cancelled_join_can_propagate_after_cleanup():
    release = asyncio.Event()
    done: list[str] = []

    async def cleanup() -> str:
        await release.wait()
        done.append("released")
        return "released"

    outer = asyncio.ensure_future(finish_shielded(cleanup(), propagate_cancel=True))
    await asyncio.sleep(0)
    outer.cancel()
    release.set()
    with pytest.raises(asyncio.CancelledError):
        await outer
    assert done == ["released"]


async def test_an_uncancelled_join_returns_even_when_propagation_is_asked():
    async def cleanup() -> str:
        return "released"

    assert await finish_shielded(cleanup(), propagate_cancel=True) == "released"


async def test_a_step_is_repeated_until_it_works(monkeypatch):
    monkeypatch.setattr(tasks, "RETRY_SECONDS", 0.01)
    failures = [ConnectionError("away"), ConnectionError("away")]

    async def step() -> None:
        if failures:
            raise failures.pop()

    await insist(step)
    assert failures == []


async def test_a_step_that_never_works_fails_with_its_own_reason(monkeypatch):
    monkeypatch.setattr(tasks, "RETRY_SECONDS", 0.01)
    monkeypatch.setattr(tasks, "PATIENCE_SECONDS", 0.05)
    calls = 0

    async def step() -> None:
        nonlocal calls
        calls += 1
        raise ConnectionError("away")

    with pytest.raises(ConnectionError):
        await insist(step)
    assert calls > 1


async def test_a_refusal_is_final():
    """Another owner or a removed account does not go away by waiting."""
    calls = 0

    async def step() -> None:
        nonlocal calls
        calls += 1
        raise ConflictError("superseded")

    with pytest.raises(ConflictError):
        await asyncio.wait_for(insist(step), 1)
    assert calls == 1
