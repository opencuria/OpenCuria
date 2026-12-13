"""Database-backed ownership lock for the single scheduled-task worker."""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from typing import TypeVar

from django.db import connections
from django.db.backends.base.base import BaseDatabaseWrapper
from django.utils import timezone

LEASE_KEY = 7_396_102_481
LEASE_ROW_KEY = 1
LEASE_SECONDS = 45

_T = TypeVar("_T")

# SQLite has no advisory locks: the lease is one row of this fixed table.
_SQLITE_INSERT = (
    'INSERT OR IGNORE INTO "scheduled_tasks_scheduler_lease" '
    "(key, owner_token, expires_at) VALUES (%s, %s, %s)"
)
_SQLITE_TAKE = (
    'UPDATE "scheduled_tasks_scheduler_lease" SET owner_token = %s, expires_at = %s '
    "WHERE key = %s AND (owner_token = %s OR expires_at <= %s)"
)
_SQLITE_RENEW = (
    'UPDATE "scheduled_tasks_scheduler_lease" SET expires_at = %s '
    "WHERE key = %s AND owner_token = %s"
)
_SQLITE_RELEASE = (
    'UPDATE "scheduled_tasks_scheduler_lease" SET owner_token = NULL, '
    "expires_at = %s WHERE key = %s AND owner_token = %s"
)


class ScheduledTaskLease:
    """Hold a PostgreSQL advisory lock or a best-effort SQLite lease.

    All connection operations run on one dedicated thread so the database
    connection holding the advisory lock remains open and thread-affine for its
    entire lifetime. SQLite lacks advisory locks, so it uses a short TTL row
    renewed by the scheduler heartbeat.
    """

    def __init__(self) -> None:
        self.owner_token = uuid.uuid4()
        self._executor = ThreadPoolExecutor(
            max_workers=1, thread_name_prefix="scheduled-task-lease"
        )
        self._connection: BaseDatabaseWrapper | None = None
        self._backend = ""
        self._held = False

    async def acquire(self) -> bool:
        """Claim exclusive ownership before any scheduler recovery work."""
        try:
            return await self._submit(self._acquire)
        except BaseException:
            try:
                await self._submit(self._close)
            finally:
                self._executor.shutdown(wait=True, cancel_futures=True)
            raise

    async def renew(self) -> bool:
        """Renew SQLite ownership or confirm the advisory lock remains held."""
        return await self._submit(self._renew)

    async def release(self) -> None:
        """Release and close the dedicated database connection."""
        try:
            await self._submit(self._release)
        finally:
            if self._connection is not None:
                await self._submit(self._close)
            self._executor.shutdown(wait=True, cancel_futures=True)

    async def _submit(self, function: Callable[[], _T]) -> _T:
        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(self._executor, function)

    def _connect(self) -> BaseDatabaseWrapper:
        if self._connection is None:
            self._connection = connections["default"].copy()
            self._connection.close_at = None
            self._connection.ensure_connection()
            self._backend = self._connection.vendor
        return self._connection

    def _acquire(self) -> bool:
        connection = self._connect()
        if self._backend == "postgresql":
            with connection.cursor() as cursor:
                cursor.execute("SELECT pg_try_advisory_lock(%s)", [LEASE_KEY])
                self._held = bool(cursor.fetchone()[0])
            if not self._held:
                self._close()
            return self._held
        if self._backend == "sqlite":
            now = timezone.now()
            expiry = now + timedelta(seconds=LEASE_SECONDS)
            with connection.cursor() as cursor:
                cursor.execute(
                    _SQLITE_INSERT, [LEASE_ROW_KEY, str(self.owner_token), expiry]
                )
                cursor.execute(
                    _SQLITE_TAKE,
                    [
                        str(self.owner_token),
                        expiry,
                        LEASE_ROW_KEY,
                        str(self.owner_token),
                        now,
                    ],
                )
                self._held = cursor.rowcount == 1
            if not self._held:
                self._close()
            return self._held
        self._close()
        raise RuntimeError(
            f"Scheduled-task lease does not support database backend {self._backend!r}"
        )

    def _renew(self) -> bool:
        if not self._held:
            return False
        if self._backend == "postgresql":
            connection = self._connect()
            key_high = (LEASE_KEY >> 32) & 0xFFFFFFFF
            key_low = LEASE_KEY & 0xFFFFFFFF
            with connection.cursor() as cursor:
                cursor.execute(
                    "SELECT EXISTS ("
                    "SELECT 1 FROM pg_locks "
                    "WHERE locktype = 'advisory' AND granted "
                    "AND pid = pg_backend_pid() AND classid = %s::oid "
                    "AND objid = %s::oid AND objsubid = 1"
                    ")",
                    [key_high, key_low],
                )
                self._held = bool(cursor.fetchone()[0])
            return self._held
        connection = self._connect()
        now = timezone.now()
        with connection.cursor() as cursor:
            cursor.execute(
                _SQLITE_RENEW,
                [
                    now + timedelta(seconds=LEASE_SECONDS),
                    LEASE_ROW_KEY,
                    str(self.owner_token),
                ],
            )
            self._held = cursor.rowcount == 1
        return self._held

    def _release(self) -> None:
        connection = self._connection
        if not self._held or connection is None:
            self._held = False
            self._close()
            return
        if self._backend == "postgresql":
            with connection.cursor() as cursor:
                cursor.execute("SELECT pg_advisory_unlock(%s)", [LEASE_KEY])
        elif self._backend == "sqlite":
            with connection.cursor() as cursor:
                cursor.execute(
                    _SQLITE_RELEASE,
                    [timezone.now(), LEASE_ROW_KEY, str(self.owner_token)],
                )
        self._held = False
        self._close()

    def _close(self) -> None:
        if self._connection is not None:
            self._connection.close()
            self._connection = None
