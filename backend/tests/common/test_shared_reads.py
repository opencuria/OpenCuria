"""Concurrent equal reads share one call, but nobody gets older state."""

from __future__ import annotations

import asyncio
import contextvars
import gc
import threading

import pytest
from asgiref.sync import async_to_sync, sync_to_async

from common.shared_reads import SharedReads

REQUEST = contextvars.ContextVar("request", default="none")


class Source:
    """A readable value; each read starts with the value of that moment."""

    def __init__(self) -> None:
        self.value = "old"
        self.reads: list[str] = []
        self.gate = asyncio.Event()

    async def read(self, key: str) -> str:
        self.reads.append(key)
        value = self.value
        await self.gate.wait()
        if value == "broken":
            raise LookupError(key)
        return value


async def settle() -> None:
    for _ in range(5):
        await asyncio.sleep(0)


async def test_callers_during_a_read_share_the_next_one():
    source = Source()
    shared = SharedReads(source.read)
    first = asyncio.create_task(shared("a"))
    await settle()
    source.value = "new"
    late = [asyncio.create_task(shared("a")) for _ in range(10)]
    await settle()
    source.gate.set()

    assert await first == "old"
    # The value changed before they asked: the running read is too old.
    assert await asyncio.gather(*late) == ["new"] * 10
    assert source.reads == ["a", "a"]


async def test_nothing_is_cached_and_keys_do_not_mix():
    source = Source()
    source.gate.set()
    shared = SharedReads(source.read)

    assert await asyncio.gather(shared("a"), shared("b")) == ["old", "old"]
    source.value = "new"
    assert await shared("a") == "new"
    assert source.reads == ["a", "b", "a"]
    assert not shared._running
    assert not shared._waiting


async def test_reads_do_not_depend_on_the_request_that_started_them():
    """Django binds database access to a thread that ends with its request."""

    async def read(_key: str) -> str:
        await asyncio.sleep(0)
        return REQUEST.get()

    async def request(name: str) -> str:
        REQUEST.set(name)
        return await shared("a")

    shared = SharedReads(read)
    assert await asyncio.gather(*map(request, "xyz")) == ["none"] * 3


def test_callers_below_async_to_sync_read_on_the_thread_that_waits():
    """Elsewhere, their database work would wait for the thread that waits."""

    async def read(_key: str) -> str:
        return await sync_to_async(lambda: threading.current_thread().name)()

    shared = SharedReads(read)

    async def callers() -> list[str]:
        return [*await asyncio.gather(shared("a"), shared("a"))]

    assert async_to_sync(callers)() == [threading.current_thread().name] * 2


async def test_a_failure_nobody_waits_for_is_dropped():
    reported: list[object] = []
    asyncio.get_running_loop().set_exception_handler(
        lambda _loop, context: reported.append(context)
    )
    source = Source()
    source.value = "broken"
    caller = asyncio.create_task(SharedReads(source.read)("a"))
    await settle()
    caller.cancel()
    await settle()
    source.gate.set()
    await settle()
    del caller
    gc.collect()
    assert not reported


async def test_a_caller_that_gives_up_leaves_the_read_to_the_others():
    source = Source()
    shared = SharedReads(source.read)
    first = asyncio.create_task(shared("a"))
    await settle()
    second, third = (asyncio.create_task(shared("a")) for _ in range(2))
    await settle()
    first.cancel()
    second.cancel()
    await settle()
    source.gate.set()

    assert await third == "old"
    assert first.cancelled()
    assert second.cancelled()


async def test_a_failed_read_fails_its_callers_and_not_the_next_ones():
    source = Source()
    source.value = "broken"
    shared = SharedReads(source.read)
    first = asyncio.create_task(shared("a"))
    await settle()
    source.value = "fixed"
    second = asyncio.create_task(shared("a"))
    await settle()
    source.gate.set()

    with pytest.raises(LookupError):
        await first
    assert await second == "fixed"
