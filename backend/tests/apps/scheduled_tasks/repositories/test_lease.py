"""The scheduler's lease is an advisory lock of one PostgreSQL connection."""

from __future__ import annotations

import pytest
from asgiref.sync import sync_to_async
from django.db import DataError, OperationalError, connection

from apps.scheduled_tasks.repositories.lease import ScheduledTaskLease

pytestmark = pytest.mark.django_db(transaction=True)


async def _backend_pid(lease: ScheduledTaskLease) -> int:
    """Return the server process of the connection that holds the lock."""

    def query() -> int:
        with lease._connect().cursor() as cursor:
            cursor.execute("SELECT pg_backend_pid()")
            return cursor.fetchone()[0]

    return await lease._submit(query)


def _end_session(pid: int) -> None:
    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_terminate_backend(%s, 5000)", [pid])


async def test_the_lease_is_exclusive_until_it_is_released() -> None:
    first, second = ScheduledTaskLease(), ScheduledTaskLease()
    try:
        assert await first.acquire()
        assert not await second.acquire()
        assert not await second.renew()
        assert await first.renew()
    finally:
        await first.release()
        await second.release()

    third = ScheduledTaskLease()
    try:
        assert await third.acquire()
    finally:
        await third.release()


async def test_a_lease_whose_connection_ended_is_lost() -> None:
    """The server drops the lock with the session; a new session does not hold it."""
    lost, successor = ScheduledTaskLease(), ScheduledTaskLease()
    try:
        assert await lost.acquire()
        await sync_to_async(_end_session)(await _backend_pid(lost))

        assert await successor.acquire()
        with pytest.raises(OperationalError):
            await lost.renew()
        assert not await lost.renew()
        assert await successor.renew()
    finally:
        await lost.release()
        await successor.release()


async def test_a_failed_claim_leaves_no_connection(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    lease = ScheduledTaskLease()
    monkeypatch.setattr(
        "apps.scheduled_tasks.repositories.lease.LEASE_KEY", "not a number"
    )

    with pytest.raises(DataError, match="invalid input syntax"):
        await lease.acquire()

    assert lease._connection is None
