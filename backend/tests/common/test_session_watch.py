"""Live connections close when the login session they belong to ends."""

from __future__ import annotations

import asyncio
import threading
from typing import Any

import pytest

from common.session_watch import (
    SESSION_ENDED_CLOSE_CODE,
    SESSION_WATCH,
    ClosingSend,
    SessionWatch,
    closed_when_ended,
)
from tests.support.rendered_logs import SECRET, rendered_logs

Message = dict[str, Any]
CLOSE: Message = {"type": "websocket.close", "code": SESSION_ENDED_CLOSE_CODE}


async def settle() -> None:
    """Let callbacks scheduled with ``run_coroutine_threadsafe`` run."""
    for _ in range(3):
        await asyncio.sleep(0)


async def test_ending_a_session_runs_its_watchers_only() -> None:
    watch = SessionWatch()
    ended: list[str] = []

    async def mark(name: str) -> None:
        ended.append(name)

    watch.watch("s:a", lambda: mark("a1"))
    watch.watch("s:a", lambda: mark("a2"))
    watch.watch("s:b", lambda: mark("b"))
    assert (watch.watched("s:a"), watch.watched("s:b")) == (2, 1)

    watch.end(["s:a", "s:unknown"])
    await settle()

    assert sorted(ended) == ["a1", "a2"]
    assert (watch.watched("s:a"), watch.watched("s:b")) == (0, 1)
    watch.end(["s:a"])
    await settle()
    assert sorted(ended) == ["a1", "a2"]


async def test_closed_connections_stop_watching() -> None:
    watch = SessionWatch()
    ended: list[str] = []

    async def mark() -> None:
        ended.append("x")

    unwatch = watch.watch("s:a", mark)
    other = watch.watch("s:a", mark)
    unwatch()
    unwatch()
    assert watch.watched("s:a") == 1
    other()
    assert watch.watched("s:a") == 0

    watch.end(["s:a"])
    await settle()
    assert ended == []


async def test_sessions_end_from_worker_threads_on_the_watchers_loop() -> None:
    """Sync views end sessions in a thread; connections close on their loop."""
    watch = SessionWatch()
    loop = asyncio.get_running_loop()
    seen: list[asyncio.AbstractEventLoop] = []
    done = asyncio.Event()

    async def record() -> None:
        seen.append(asyncio.get_running_loop())
        done.set()

    watch.watch("s:a", record)
    thread = threading.Thread(target=watch.end, args=(["s:a"],))
    thread.start()
    thread.join()

    await asyncio.wait_for(done.wait(), 5)
    assert seen == [loop]


async def test_a_watcher_that_fails_is_logged_not_raised() -> None:
    watch = SessionWatch()
    called = asyncio.Event()

    async def broken() -> None:
        called.set()
        raise RuntimeError(f"socket already gone {SECRET}")

    watch.watch("s:a", broken)
    with rendered_logs() as logs:
        watch.end(["s:a"])
        await asyncio.wait_for(called.wait(), 5)
        await settle()

    assert logs.event("session_watch_close_failed")["level"] == "warning"
    assert SECRET not in logs.text


def test_watchers_of_closed_loops_are_skipped() -> None:
    watch = SessionWatch()
    loop = asyncio.new_event_loop()

    async def register() -> None:
        async def never() -> None:
            raise AssertionError("must not run")

        watch.watch("s:a", never)

    loop.run_until_complete(register())
    loop.close()

    watch.end(["s:a"])

    assert watch.watched("s:a") == 0


async def test_a_closing_send_closes_once_and_drops_later_messages() -> None:
    sent: list[Message] = []

    async def send(message: Message) -> None:
        sent.append(message)

    closing = ClosingSend(send, CLOSE)
    await closing({"type": "websocket.accept"})
    await closing.close()
    await closing.close()
    await closing({"type": "websocket.send", "text": "late"})

    assert sent == [{"type": "websocket.accept"}, CLOSE]


async def test_a_websocket_that_closed_itself_is_not_closed_again() -> None:
    sent: list[Message] = []

    async def send(message: Message) -> None:
        sent.append(message)

    closing = ClosingSend(send, CLOSE)
    await closing({"type": "websocket.close", "code": 1000})
    await closing.close()

    assert sent == [{"type": "websocket.close", "code": 1000}]


async def test_closed_when_ended_watches_while_the_connection_is_open() -> None:
    sent: list[Message] = []
    closed = asyncio.Event()

    async def send(message: Message) -> None:
        sent.append(message)
        if message["type"] == "websocket.close":
            closed.set()

    async with closed_when_ended("s:guarded", send, CLOSE) as guarded:
        await guarded({"type": "websocket.accept"})
        assert SESSION_WATCH.watched("s:guarded") == 1
        SESSION_WATCH.end(["s:guarded"])
        await asyncio.wait_for(closed.wait(), 5)
        await guarded({"type": "websocket.send", "text": "dropped"})

    assert sent == [{"type": "websocket.accept"}, CLOSE]
    assert SESSION_WATCH.watched("s:guarded") == 0


@pytest.mark.parametrize("error", [RuntimeError, ValueError])
async def test_the_watch_ends_even_when_the_connection_fails(error) -> None:
    async def send(_message: Message) -> None:
        return None

    with pytest.raises(error):
        async with closed_when_ended("s:failing", send, CLOSE):
            raise error("proxy failed")

    assert SESSION_WATCH.watched("s:failing") == 0
