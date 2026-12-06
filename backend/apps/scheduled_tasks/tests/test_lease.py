from __future__ import annotations

import asyncio

import pytest

from apps.scheduled_tasks.repositories.lease import LEASE_KEY, ScheduledTaskLease


@pytest.mark.django_db(transaction=True)
def test_sqlite_lease_is_exclusive_and_released():
    async def scenario():
        first = ScheduledTaskLease()
        second = ScheduledTaskLease()
        try:
            assert await first.acquire()
            assert not await second.acquire()
            assert await first.renew()
        finally:
            await first.release()
            await second.release()
        third = ScheduledTaskLease()
        try:
            assert await third.acquire()
        finally:
            await third.release()

    asyncio.run(scenario())


@pytest.mark.asyncio
async def test_postgres_renew_checks_database_lock_and_server_connection(
    monkeypatch,
):
    lease = ScheduledTaskLease()
    lease._held = True
    lease._backend = "postgresql"
    calls: list[tuple[str, object]] = []

    class FakeCursor:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return None

        def execute(self, sql, params):
            calls.append((sql, params))

        def fetchone(self) -> tuple[bool]:
            return (True,)

    class FakeConnection:
        """The lease's dedicated PostgreSQL connection (a copy of the default)."""

        vendor = "postgresql"
        close_at: float | None = 0.0

        def copy(self) -> FakeConnection:
            return self

        def ensure_connection(self) -> None:
            return None

        def cursor(self):
            return FakeCursor()

    connection = FakeConnection()
    monkeypatch.setattr(
        "apps.scheduled_tasks.repositories.lease.connections", {"default": connection}
    )
    try:
        assert await lease.renew()
        assert calls
        sql, params = calls[0]
        assert "pg_locks" in sql
        assert "pg_backend_pid()" in sql
        assert params == [(LEASE_KEY >> 32) & 0xFFFFFFFF, LEASE_KEY & 0xFFFFFFFF]

        class LostCursor(FakeCursor):
            def fetchone(self) -> tuple[bool]:
                return (False,)

        connection.cursor = LostCursor
        assert not await lease.renew()
        assert lease._held is False
    finally:
        lease._executor.shutdown(wait=True, cancel_futures=True)
