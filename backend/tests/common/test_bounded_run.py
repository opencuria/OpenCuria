"""A process ends with its main coroutine, whatever that left behind."""

from __future__ import annotations

import asyncio
import time

import pytest

from common.bounded_run import run_bounded
from tests.config.interpreter_fixtures import run_python

_STUBBORN = """
import asyncio
from common.bounded_run import run_bounded

async def tidy_up():
    try:
        await asyncio.sleep(60)
    finally:
        print("tidies up", flush=True)
        # Another task, as streams that are closed at a service that is gone.
        await asyncio.shield(asyncio.create_task(asyncio.sleep(60), name="closing"))

async def main():
    asyncio.create_task(tidy_up(), name="stubborn")
    await asyncio.sleep(0)
    {end}

run_bounded(main(), leftover_seconds=0.3)
print("not reached")
"""


def test_a_task_that_does_not_end_cannot_keep_the_process() -> None:
    began = time.monotonic()
    done = run_python(_STUBBORN.format(end="print('main is over', flush=True)"))
    assert time.monotonic() - began < 30
    assert done.returncode == 0
    assert "main is over\ntidies up\n" in done.stdout
    assert "process_ended_with_work_left" in done.stdout + done.stderr
    assert "stubborn" in done.stdout + done.stderr
    assert "not reached" not in done.stdout


def test_the_exit_status_tells_that_the_main_coroutine_failed() -> None:
    done = run_python(_STUBBORN.format(end="raise RuntimeError('main failed')"))
    assert done.returncode == 1
    assert "RuntimeError" in done.stdout + done.stderr


def test_leftovers_tidy_up_before_the_end() -> None:
    order: list[str] = []

    async def serve() -> None:
        try:
            await asyncio.sleep(60)
        finally:
            order.append("asked")
            await asyncio.sleep(0.02)
            order.append("tidy")

    serving: list[asyncio.Task[None]] = []

    async def main() -> None:
        serving.append(asyncio.create_task(serve()))
        await asyncio.sleep(0)
        order.append("over")

    run_bounded(main())
    assert order == ["over", "asked", "tidy"]
    assert serving[0].cancelled()


def test_an_error_of_the_main_coroutine_is_passed_on() -> None:
    async def main() -> None:
        raise LookupError("nothing there")

    with pytest.raises(LookupError, match="nothing there"):
        run_bounded(main())
