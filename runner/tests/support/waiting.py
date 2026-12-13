"""Waiting in tests for state the code under test signals no event for."""

from __future__ import annotations

import asyncio
import threading
import time
from collections.abc import Callable


async def eventually(
    predicate: Callable[[], bool], *, timeout: float = 5.0, interval: float = 0.01
) -> None:
    """Return once *predicate* holds; raise ``TimeoutError`` after *timeout*."""
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while not predicate():
        if loop.time() > deadline:
            raise asyncio.TimeoutError(f"condition not met within {timeout}s")
        await asyncio.sleep(interval)


async def eventually_in_thread(
    predicate: Callable[[], bool], *, timeout: float = 5.0, interval: float = 0.01
) -> bool:
    """Whether a blocking *predicate* (file system, /proc) holds within *timeout*.

    The predicate runs in a worker thread, so the event loop keeps running.
    """
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while not await asyncio.to_thread(predicate):
        if loop.time() > deadline:
            return False
        await asyncio.sleep(interval)
    return True


def wait_until(
    predicate: Callable[[], bool], *, timeout: float = 5.0, interval: float = 0.01
) -> bool:
    """Whether *predicate* holds within *timeout*, for tests without an event loop."""
    deadline = time.monotonic() + timeout
    pause = threading.Event()
    while not predicate():
        if time.monotonic() > deadline:
            return False
        pause.wait(interval)
    return True
