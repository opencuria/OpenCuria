"""Real row-lock contention between independent PostgreSQL sessions."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor
from queue import Queue
from typing import TypeVar

import pytest
from django.db import connection, connections, transaction

from tests.support.waiting import wait_until

ResultT = TypeVar("ResultT")


def race_behind_lock(
    hold: Callable[[], object], actions: Sequence[Callable[[], ResultT]]
) -> list[ResultT]:
    """Run *actions* at once, each on its own session, behind *hold*'s row lock.

    *hold* takes a row lock in a transaction of this thread. The lock is
    released only once every action's session waits for a lock in PostgreSQL,
    so the actions really contend instead of happening to run one after
    another. Returns their results in order; other databases have no row locks
    and skip the test.
    """
    if connection.vendor != "postgresql":
        pytest.skip("requires real PostgreSQL row locks")
    pids: Queue[int] = Queue()

    def worker(action: Callable[[], ResultT]) -> ResultT:
        connections.close_all()
        try:
            with connection.cursor() as cursor:
                cursor.execute("SET lock_timeout = '10s'")
                cursor.execute("SELECT pg_backend_pid()")
                pids.put(cursor.fetchone()[0])
            return action()
        finally:
            connections.close_all()

    with ThreadPoolExecutor(max_workers=len(actions)) as pool:
        with transaction.atomic():
            hold()
            futures = [pool.submit(worker, action) for action in actions]
            ids = [pids.get(timeout=5) for _ in actions]
            assert len(set(ids)) == len(ids)

            def all_blocked() -> bool:
                with connection.cursor() as cursor:
                    cursor.execute(
                        "SELECT count(*) FROM pg_stat_activity "
                        "WHERE pid = ANY(%s) AND wait_event_type = 'Lock'",
                        [ids],
                    )
                    return cursor.fetchone()[0] == len(ids)

            assert wait_until(all_blocked), (
                "every worker must reach real DB lock contention"
            )
        return [future.result(timeout=15) for future in futures]
