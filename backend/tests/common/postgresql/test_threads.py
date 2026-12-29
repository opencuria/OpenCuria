"""Work beside the requests gives its database connection back at its end."""

from __future__ import annotations

import asyncio
import gc
import threading
from collections.abc import Iterator

import pytest
from asgiref.sync import sync_to_async
from django.db import connection

from common.postgresql import base
from common.postgresql.threads import database_thread
from tests.support.waiting import wait_until

pytestmark = pytest.mark.django_db(transaction=True)


@pytest.fixture(autouse=True)
def own_connections(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """No parked connection of another test, and none of these left for the next.

    Without the garbage collector only what is closed on purpose is closed.
    """
    idle = base.ParkedConnections()
    monkeypatch.setattr(base, "_connections", idle)
    gc.disable()
    yield
    gc.enable()
    while (left := idle._pop()) is not None:
        left.connection.close()


def _process_id() -> tuple[int, int]:
    """The thread of the caller and the server process of its connection."""
    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_backend_pid()")
        return threading.get_ident(), int(cursor.fetchone()[0])


def _count(processes: set[int]) -> int:
    """How many of the server's *processes* still have a client."""
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT count(*) FROM pg_stat_activity WHERE pid = ANY(%s)",
            [list(processes)],
        )
        return int(cursor.fetchone()[0])


async def _work(*, fails: bool = False) -> tuple[int, int]:
    async with database_thread():
        found = await sync_to_async(_process_id)()
        if fails:
            raise RuntimeError("the run failed")
    return found


async def test_calls_have_one_thread_and_connection_that_nobody_else_has():
    outside = await sync_to_async(_process_id)()
    async with database_thread():
        first = await sync_to_async(_process_id)()
        assert first == await sync_to_async(_process_id)()
        assert first[0] != outside[0]
        assert first[1] != outside[1]


async def test_the_next_work_takes_the_connection_of_the_one_before():
    _, first = await _work()
    with pytest.raises(RuntimeError, match="the run failed"):
        await _work(fails=True)
    _, last = await _work()
    assert first == last


async def test_many_at_once_leave_only_a_few_connections_open():
    """They used to stay until Python looked for garbage: too many for the server."""
    found = await asyncio.gather(*(_work() for _ in range(3 * base.MAX_PARKED)))
    processes = {process for _, process in found}
    assert len(processes) > base.MAX_PARKED
    # The server ends a process a moment later.
    assert await sync_to_async(wait_until)(lambda: _count(processes) <= base.MAX_PARKED)


async def test_work_that_is_cancelled_gives_its_connection_back_too():
    begun: asyncio.Future[int] = asyncio.get_running_loop().create_future()

    async def endless() -> None:
        async with database_thread():
            begun.set_result((await sync_to_async(_process_id)())[1])
            await asyncio.Event().wait()

    task = asyncio.create_task(endless())
    process = await begun
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert (await _work())[1] == process
