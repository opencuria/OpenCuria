"""Tests for wake-ups within a process, across processes and without Redis."""

from __future__ import annotations

import asyncio
import threading
import uuid
from collections.abc import AsyncIterator, Callable
from typing import Any

import pytest
from redis.asyncio import Redis
from structlog.testing import capture_logs

from common import wake_signals as module
from common.wake_signals import Wake, WakeSignals, wake_signals

#: A wait that only a signal may end.
LONG = 30.0
UNREACHABLE = "redis://127.0.0.1:1/0"


async def woken(wake: Wake, within: float = 5.0) -> bool:
    """Whether a signal ends a wait that would otherwise take :data:`LONG`."""
    try:
        await asyncio.wait_for(wake.wait(LONG), within)
    except TimeoutError:
        return False
    return True


@pytest.fixture
async def connect() -> AsyncIterator[Callable[..., WakeSignals]]:
    """Create signals that close with the test."""
    opened: list[WakeSignals] = []

    def create(url: str | None, *, channel: str = "test") -> WakeSignals:
        opened.append(WakeSignals(url, channel=channel))
        return opened[-1]

    yield create
    for signals in opened:
        await signals.close()


async def test_a_signal_that_arrives_before_the_wait_is_kept() -> None:
    """Work done between reading the state and waiting cannot lose a signal."""
    wake = Wake()
    wake.set()

    assert await woken(wake)
    # It counts once: the next wait needs a new signal.
    assert not await woken(wake, within=0.01)


async def test_a_wait_ends_without_a_signal() -> None:
    """The waiter looks again by itself after its own interval."""
    await asyncio.wait_for(Wake().wait(0.001), 5)


async def test_signals_reach_only_their_waiters_in_this_process(
    connect: Callable[..., WakeSignals],
) -> None:
    """A signal needs no Redis here, and may come from any thread."""
    signals = connect(None)
    wanted, other = Wake(), Wake()

    with signals.listen("wanted", wanted), signals.listen("other", other):
        thread = threading.Thread(target=signals.notify, args=("wanted",))
        thread.start()
        assert await woken(wanted)
        thread.join()
        assert not await woken(other, within=0.01)

    signals.notify("wanted")
    assert not await woken(wanted, within=0.01)


async def test_a_signal_crosses_processes(
    relay_redis: tuple[str, Redis], connect: Callable[..., WakeSignals]
) -> None:
    """Another process's signal wakes the waiter through Redis, by name only."""
    url, redis = relay_redis
    channel = uuid.uuid4().hex
    here, there = connect(url, channel=channel), connect(url, channel=channel)
    wake, other = Wake(), Wake()

    with here.listen("queued", wake), here.listen("other", other):
        # The subscription itself wakes every waiter once it is there.
        assert await woken(wake)
        assert await woken(other)
        async with redis.pubsub() as wire:
            await wire.subscribe(channel)
            await asyncio.to_thread(there.notify, "queued")
            assert await woken(wake)
            assert not await woken(other, within=0.01)
            async for message in wire.listen():
                if message["type"] == "message":
                    # The whole message: who sent it and the name, no data.
                    assert isinstance(message["data"], bytes)
                    _origin, name = message["data"].split(b" ")
                    assert name == b"queued"
                    break


async def test_waiters_look_again_after_redis_was_gone(
    relay_redis: tuple[str, Any],
    connect: Callable[..., WakeSignals],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Signals sent while the subscription was down may be lost: wake everyone."""
    monkeypatch.setattr(module, "RECONNECT_SECONDS", 0.01)
    url, redis = relay_redis
    signals = connect(url)
    wake = Wake()

    with signals.listen("queued", wake), capture_logs() as logs:
        assert await woken(wake)
        await redis.execute_command("CLIENT", "KILL", "TYPE", "pubsub")
        assert await woken(wake)

    assert [log["event"] for log in logs] == ["wake_signals_reconnecting"]


async def test_an_unreachable_redis_only_costs_the_other_processes_signal(
    connect: Callable[..., WakeSignals],
) -> None:
    """A write that announces itself never fails because of its signal."""
    signals = connect(UNREACHABLE)
    wake = Wake()

    with signals.listen("queued", wake), capture_logs() as logs:
        await asyncio.to_thread(signals.notify, "queued")
        assert await woken(wake)

    [failure] = [log for log in logs if log["event"] == "wake_signal_not_published"]
    assert failure["error"] == "ConnectionError"


async def test_closed_signals_leave_no_subscription(
    relay_redis: tuple[str, Redis], connect: Callable[..., WakeSignals]
) -> None:
    """Closing ends the one task the process's waiters shared."""
    url, _ = relay_redis
    signals = connect(url)
    wake = Wake()
    with signals.listen("queued", wake), signals.listen("queued", Wake()):
        assert await woken(wake)
        running = [t for t in asyncio.all_tasks() if t.get_name() == "wake-signals"]
        assert len(running) == 1

    await signals.close()

    assert running[0].done()


def test_a_process_has_one_set_of_signals() -> None:
    """Publishers and waiters of a process share the connection."""
    assert wake_signals() is wake_signals()
