"""Live connections close when their login session or their access ends."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable
from typing import Any

import pytest
from django.db import OperationalError
from redis.asyncio import Redis

from common import session_watch
from common.session_watch import (
    SESSION_ENDED_CLOSE_CODE,
    ClosingSend,
    SessionWatch,
    announce_changed_sharing,
    announce_ended_session,
    closed_when_ended,
)
from common.wake_signals import WakeSignals
from tests.support.rendered_logs import SECRET, rendered_logs

Message = dict[str, Any]
CLOSE: Message = {"type": "websocket.close", "code": SESSION_ENDED_CLOSE_CODE}
USER, STRANGER = 7, 8
WORKSPACE = "workspace-1"


class Session:
    """A session in the database, as its connections read it."""

    def __init__(self) -> None:
        self.live = True
        self.failure: Exception | None = None
        self.read = asyncio.Event()
        self.closed = asyncio.Event()

    async def lasts(self) -> bool:
        self.read.set()
        if self.failure is not None:
            raise self.failure
        return self.live

    async def close(self) -> None:
        self.closed.set()

    async def was_read(self) -> None:
        """Wait for a read from now on."""
        self.read.clear()
        await asyncio.wait_for(self.read.wait(), 5)


def watches() -> int:
    return sum(t.get_name() == "session-watch" for t in asyncio.all_tasks())


async def test_connections_read_their_session_when_one_of_the_user_ends() -> None:
    ended, kept, foreign = Session(), Session(), Session()
    watched = [
        SessionWatch(USER, ended.lasts, ended.close),
        SessionWatch(USER, kept.lasts, kept.close),
        SessionWatch(STRANGER, foreign.lasts, foreign.close),
    ]
    for session in (ended, kept, foreign):
        await asyncio.wait_for(session.read.wait(), 5)
    foreign.read.clear()

    ended.live = False
    # Sync views end sessions in a thread.
    await asyncio.to_thread(announce_ended_session, USER)

    await asyncio.wait_for(ended.closed.wait(), 5)
    assert not kept.closed.is_set()
    assert not foreign.read.is_set()
    for watch in watched:
        watch.stop()
    await asyncio.sleep(0)
    assert watches() == 0


async def test_connections_into_a_workspace_read_their_access_when_it_changes() -> None:
    """Whoever loses the workspace is out; the others stay."""
    lost, kept, elsewhere = Session(), Session(), Session()
    watched = [
        SessionWatch(USER, lost.lasts, lost.close, workspace_id=WORKSPACE),
        SessionWatch(STRANGER, kept.lasts, kept.close, workspace_id=WORKSPACE),
        SessionWatch(
            STRANGER, elsewhere.lasts, elsewhere.close, workspace_id="workspace-2"
        ),
    ]
    for session in (lost, kept, elsewhere):
        await asyncio.wait_for(session.read.wait(), 5)
        session.read.clear()

    lost.live = False
    await asyncio.to_thread(announce_changed_sharing, WORKSPACE)

    await asyncio.wait_for(lost.closed.wait(), 5)
    await asyncio.wait_for(kept.read.wait(), 5)
    assert not kept.closed.is_set()
    assert not elsewhere.read.is_set()
    for watch in watched:
        watch.stop()


@pytest.fixture
async def processes(
    relay_redis: tuple[str, Redis], monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[Callable[[int], None]]:
    """Give two API processes one Redis; yield how to act as one of them."""
    url, _ = relay_redis
    signals = [WakeSignals(url), WakeSignals(url)]

    def act_as(process: int) -> None:
        monkeypatch.setattr(session_watch, "wake_signals", lambda: signals[process])

    yield act_as
    for each in signals:
        await each.close()


async def test_a_session_ends_in_another_api_process(
    processes: Callable[[int], None],
) -> None:
    """Two API processes serve while an update switches from one to the other."""
    session = Session()
    processes(0)
    watch = SessionWatch(USER, session.lasts, session.close)
    # Once by itself, and again when the subscription is there.
    await asyncio.wait_for(session.read.wait(), 5)
    await session.was_read()

    session.live = False
    processes(1)
    await asyncio.to_thread(announce_ended_session, USER)

    await asyncio.wait_for(session.closed.wait(), 5)
    watch.stop()


async def test_a_session_that_ended_while_the_connection_opened_closes_it() -> None:
    session = Session()
    session.live = False

    SessionWatch(USER, session.lasts, session.close)

    await asyncio.wait_for(session.closed.wait(), 5)


async def test_an_end_that_nobody_announces_is_found(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A session expires, and a signal can get lost."""
    monkeypatch.setattr(session_watch, "READ_SECONDS", 0.01)
    session = Session()
    SessionWatch(USER, session.lasts, session.close)
    await session.was_read()

    session.live = False

    await asyncio.wait_for(session.closed.wait(), 5)


async def test_a_database_that_is_away_closes_nothing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(session_watch, "RETRY_SECONDS", 0.01)
    session = Session()
    session.failure = OperationalError(f"server closed the connection {SECRET}")

    with rendered_logs() as logs:
        SessionWatch(USER, session.lasts, session.close)
        await session.was_read()
        await session.was_read()
        assert not session.closed.is_set()
        session.failure, session.live = None, False
        await asyncio.wait_for(session.closed.wait(), 5)

    assert "session_watch_read_failed" in logs.text
    assert SECRET not in logs.text


async def test_a_connection_that_fails_to_close_is_logged_not_raised() -> None:
    session = Session()
    session.live = False
    called = asyncio.Event()

    async def broken() -> None:
        called.set()
        raise RuntimeError(f"socket already gone {SECRET}")

    with rendered_logs() as logs:
        SessionWatch(USER, session.lasts, broken)
        await asyncio.wait_for(called.wait(), 5)
        await asyncio.sleep(0)

    assert logs.event("session_watch_close_failed")["level"] == "warning"
    assert SECRET not in logs.text


async def test_closing_a_connection_may_stop_its_watch() -> None:
    """Disconnecting a client runs its disconnect handler, and then goes on."""
    session = Session()
    session.live = False
    started: list[SessionWatch] = []

    async def close() -> None:
        started[0].stop()
        await asyncio.sleep(0)
        await session.close()

    started.append(SessionWatch(USER, session.lasts, close))

    await asyncio.wait_for(session.closed.wait(), 5)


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


async def test_a_websocket_is_watched_while_it_is_open() -> None:
    sent: list[Message] = []
    session = Session()

    async def send(message: Message) -> None:
        sent.append(message)
        if message["type"] == "websocket.close":
            await session.close()

    async with closed_when_ended(
        USER, session.lasts, send, CLOSE, workspace_id=WORKSPACE
    ) as guarded:
        await guarded({"type": "websocket.accept"})
        await asyncio.wait_for(session.read.wait(), 5)
        session.live = False
        announce_ended_session(USER)
        await asyncio.wait_for(session.closed.wait(), 5)
        await guarded({"type": "websocket.send", "text": "dropped"})

    assert sent == [{"type": "websocket.accept"}, CLOSE]


@pytest.mark.parametrize("error", [RuntimeError, ValueError])
async def test_the_watch_ends_even_when_the_connection_fails(
    error: type[Exception],
) -> None:
    session = Session()

    async def send(_message: Message) -> None:
        return None

    async def fail(work: Awaitable[object]) -> None:
        async with closed_when_ended(
            USER, session.lasts, send, CLOSE, workspace_id=WORKSPACE
        ):
            await work
            raise error("proxy failed")

    with pytest.raises(error):
        await fail(session.was_read())

    await asyncio.sleep(0)
    assert watches() == 0
