"""File-backed SQLite recovery transactions wait for a competing writer."""

import sqlite3
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from threading import Event
from unittest.mock import Mock

import pytest
from django.db import connection, connections, transaction
from django.db.backends.sqlite3.base import DatabaseWrapper
from django.test.utils import CaptureQueriesContext

from apps.runners.repositories.lifecycle import OperationRepository


@pytest.mark.django_db
def test_idle_delivery_poll_does_not_take_writer_lock(runner):
    approval = Mock(side_effect=AssertionError("Idle polling must not check approval"))
    with CaptureQueriesContext(connection) as queries:
        assert OperationRepository.candidates(delivery_allowed=approval) == []
    approval.assert_not_called()
    assert all(
        query["sql"].lstrip().upper().startswith("SELECT")
        for query in queries.captured_queries
    )


def test_atomic_read_then_write_waits_for_competing_writer(tmp_path, django_db_blocker):
    if connection.vendor != "sqlite":
        pytest.skip("SQLite-specific transaction behavior")
    config = deepcopy(connection.settings_dict)
    config["NAME"] = str(tmp_path / "contention.sqlite3")
    writer = sqlite3.connect(config["NAME"], isolation_level=None)
    writer.execute("CREATE TABLE counter (value INTEGER NOT NULL)")
    writer.execute("INSERT INTO counter VALUES (0)")
    writer.execute("BEGIN IMMEDIATE")
    writer.execute("UPDATE counter SET value = value + 1")
    attempting = Event()
    entered = Event()
    statements: list[str] = []

    def recover() -> None:
        db = DatabaseWrapper(config, alias="sqlite-contention")
        # Only this worker thread resolves the alias to the private connection.
        connections["sqlite-contention"] = db
        try:
            db.ensure_connection()
            db.connection.set_trace_callback(statements.append)
            attempting.set()
            # Django's outer atomic block issues the BEGIN under test.
            with transaction.atomic(using="sqlite-contention"):
                entered.set()
                with db.cursor() as cursor:
                    cursor.execute("SELECT value FROM counter")
                    assert cursor.fetchone()[0] == 1
                    cursor.execute("UPDATE counter SET value = value + 1")
        finally:
            del connections["sqlite-contention"]
            db.close()

    with django_db_blocker.unblock(), ThreadPoolExecutor(max_workers=1) as pool:
        recovery = pool.submit(recover)
        try:
            assert attempting.wait(5)
            # DEFERRED would enter immediately, read the old value, and fail
            # its write upgrade. IMMEDIATE waits before its first read.
            assert not entered.wait(0.05)
            assert not recovery.done()
            writer.commit()
            # Raises whatever failed inside the recovery transaction.
            recovery.result(timeout=5)
        finally:
            writer.rollback()
            writer.close()
    assert "BEGIN IMMEDIATE" in statements
    with sqlite3.connect(config["NAME"]) as verification:
        assert verification.execute("SELECT value FROM counter").fetchone()[0] == 2
