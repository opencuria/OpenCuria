"""Database-backed ownership lock for the single scheduled-task worker."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from typing import TypeVar

from django.db import connections
from django.db.backends.base.base import BaseDatabaseWrapper

LEASE_KEY = 7_396_102_481

_T = TypeVar("_T")


class ScheduledTaskLease:
    """Own the scheduler through a PostgreSQL advisory lock.

    All connection operations run on one dedicated thread so the database
    connection holding the advisory lock remains open and thread-affine for its
    entire lifetime. The lock ends with its connection.
    """

    def __init__(self) -> None:
        self._executor = ThreadPoolExecutor(
            max_workers=1, thread_name_prefix="scheduled-task-lease"
        )
        self._connection: BaseDatabaseWrapper | None = None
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
        """Confirm that the advisory lock remains held."""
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
        return self._connection

    def _acquire(self) -> bool:
        with self._connect().cursor() as cursor:
            cursor.execute("SELECT pg_try_advisory_lock(%s)", [LEASE_KEY])
            self._held = bool(cursor.fetchone()[0])
        if not self._held:
            self._close()
        return self._held

    def _renew(self) -> bool:
        if not self._held:
            return False
        key_high = (LEASE_KEY >> 32) & 0xFFFFFFFF
        key_low = LEASE_KEY & 0xFFFFFFFF
        with self._connect().cursor() as cursor:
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

    def _release(self) -> None:
        connection = self._connection
        if self._held and connection is not None:
            with connection.cursor() as cursor:
                cursor.execute("SELECT pg_advisory_unlock(%s)", [LEASE_KEY])
        self._held = False
        self._close()

    def _close(self) -> None:
        if self._connection is not None:
            self._connection.close()
            self._connection = None
