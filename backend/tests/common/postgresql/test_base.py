"""Requests reuse each other's healthy PostgreSQL connections, nothing else."""

from __future__ import annotations

import socket
import threading
import time
from collections.abc import Iterator

import psycopg2
import pytest
from django.db import DEFAULT_DB_ALIAS, OperationalError, connections
from django.db.backends.base.base import BaseDatabaseWrapper
from pytest_django import DjangoDbBlocker

from common.postgresql import base
from common.postgresql.base import MAX_PARKED, MAX_PARKED_SECONDS, DatabaseWrapper


class _Connection:
    """An open driver connection: a socket whose other end is the server."""

    def __init__(self, *, broken: bool = False) -> None:
        self._client, self.server = socket.socketpair()
        self._broken = broken

    @property
    def is_open(self) -> bool:
        return self._client.fileno() >= 0

    @property
    def closed(self) -> int:
        return int(not self.is_open)

    def fileno(self) -> int:
        return self._client.fileno()

    def close(self) -> None:
        self._client.close()
        self.server.close()

    def cursor(self) -> object:
        assert self._broken, "a healthy connection needs no check"
        raise psycopg2.OperationalError("terminating connection")


@pytest.fixture
def parked(
    monkeypatch: pytest.MonkeyPatch, django_db_blocker: DjangoDbBlocker
) -> Iterator[base.ParkedConnections]:
    """The process's parked connections, empty before and after the test.

    The connections are fakes: nothing here reaches a database.
    """
    idle = base.ParkedConnections()
    monkeypatch.setattr(base, "_connections", idle)
    with django_db_blocker.unblock():
        yield idle
    while (left := idle._pop()) is not None:
        left.connection.close()


def _request(name: str = "opencuria") -> DatabaseWrapper:
    """The database wrapper of one request thread."""
    settings = connections[DEFAULT_DB_ALIAS].settings_dict
    return DatabaseWrapper(
        {
            **settings,
            "NAME": name,
            "HOST": "db",
            "PORT": "5432",
            "USER": "app",
            "OPTIONS": {},
            "CONN_MAX_AGE": None,
        }
    )


def _connected(name: str = "opencuria", *, broken: bool = False) -> DatabaseWrapper:
    request = _request(name)
    request.connection = _Connection(broken=broken)
    request.autocommit = True
    return request


def test_the_next_request_takes_the_connection_of_an_ended_one(
    parked: base.ParkedConnections,
) -> None:
    ended = _connected()
    connection = ended.connection

    ended.close_if_unusable_or_obsolete()

    assert ended.connection is None
    assert _request().get_new_connection({}) is connection
    assert connection.is_open
    connection.close()


def test_a_request_without_a_parked_connection_opens_one(
    parked: base.ParkedConnections, monkeypatch: pytest.MonkeyPatch
) -> None:
    opened = _Connection()
    monkeypatch.setattr(
        base.base.DatabaseWrapper, "get_new_connection", lambda _self, _params: opened
    )

    assert _request().get_new_connection({}) is opened
    opened.close()


def test_connections_to_another_database_are_closed(
    parked: base.ParkedConnections,
) -> None:
    ended = _connected("other")
    connection = ended.connection
    ended.close_if_unusable_or_obsolete()

    assert parked.take(_request()._database) is None
    assert not connection.is_open


def test_a_connection_the_server_ended_is_closed_and_the_next_one_used(
    parked: base.ParkedConnections,
) -> None:
    healthy, ended = _Connection(), _Connection()
    parked.park("db", healthy)
    parked.park("db", ended)
    ended.server.close()

    assert parked.take("db") is healthy
    assert not ended.is_open
    healthy.close()


def test_a_parked_connection_someone_closed_is_never_handed_out(
    parked: base.ParkedConnections,
) -> None:
    healthy, closed = _Connection(), _Connection()
    parked.park("db", healthy)
    parked.park("db", closed)
    closed.close()

    assert parked.take("db") is healthy
    healthy.close()


def test_parked_connections_expire(
    parked: base.ParkedConnections, monkeypatch: pytest.MonkeyPatch
) -> None:
    first, second = _Connection(), _Connection()
    now = time.monotonic()
    monkeypatch.setattr(base.time, "monotonic", lambda: now)
    parked.park("db", first)
    monkeypatch.setattr(time, "monotonic", lambda: now + MAX_PARKED_SECONDS + 1)
    parked.park("db", second)
    assert not first.is_open, "parking closes expired connections"
    monkeypatch.setattr(time, "monotonic", lambda: now + 2 * MAX_PARKED_SECONDS + 2)

    assert parked.take("db") is None
    assert not second.is_open


def test_a_burst_keeps_only_the_last_used_connections(
    parked: base.ParkedConnections,
) -> None:
    burst = [_Connection() for _ in range(MAX_PARKED + 3)]
    for connection in burst:
        parked.park("db", connection)

    assert [connection.is_open for connection in burst] == [False] * 3 + [
        True
    ] * MAX_PARKED
    assert parked.take("db") is burst[-1]
    burst[-1].close()


def test_failed_connections_are_closed_not_parked(
    parked: base.ParkedConnections,
) -> None:
    failed = _connected(broken=True)
    connection = failed.connection
    failed.errors_occurred = True

    failed.close_if_unusable_or_obsolete()

    assert not connection.is_open
    assert parked.take(failed._database) is None


def test_a_request_ends_quietly_while_the_server_is_down(
    parked: base.ParkedConnections, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A connection that ended during the request is dropped, not replaced."""

    def refuse() -> None:
        raise OperationalError("connection refused")

    request = _connected()
    monkeypatch.setattr(request, "connect", refuse)
    request.connection.close()

    request.close_if_unusable_or_obsolete()

    assert request.connection is None
    assert parked.take(request._database) is None


def test_an_explicit_close_really_closes(parked: base.ParkedConnections) -> None:
    """The scheduler's advisory lock ends with its connection."""
    lease = _connected()
    connection = lease.connection

    lease.close()

    assert not connection.is_open
    assert parked.take(lease._database) is None


def test_a_thread_without_requests_replaces_an_ended_connection(
    parked: base.ParkedConnections, monkeypatch: pytest.MonkeyPatch
) -> None:
    worker, opened = _connected(), _Connection()
    monkeypatch.setattr(
        worker, "connect", lambda: setattr(worker, "connection", opened)
    )
    worker.ensure_connection()
    assert worker.connection is not opened, "a working connection stays"

    worker.connection.close()
    worker.ensure_connection()

    assert worker.connection is opened
    opened.close()


def test_a_transaction_never_continues_on_another_connection(
    parked: base.ParkedConnections,
) -> None:
    worker = _connected()
    ended = worker.connection
    ended.close()
    worker.in_atomic_block = True

    worker.ensure_connection()

    assert worker.connection is ended


@pytest.mark.django_db(transaction=True)
def test_a_thread_survives_a_restart_of_the_server() -> None:
    admin = connections[DEFAULT_DB_ALIAS]
    worker = admin.copy()

    def session(database: BaseDatabaseWrapper) -> int:
        with database.cursor() as cursor:
            cursor.execute("SELECT pg_backend_pid()")
            return cursor.fetchone()[0]

    ended = session(worker)
    with admin.cursor() as cursor:
        cursor.execute("SELECT pg_terminate_backend(%s, 5000)", [ended])

    assert session(worker) not in {ended, session(admin)}
    worker.close()


class _RestartingServer:
    """Refuses connections for some seconds of a clock that only waiting moves."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.now = 1000.0
        self.back_at = 0.0
        self.attempts = 0
        self.connection = object()
        monkeypatch.setattr(base.time, "monotonic", lambda: self.now)
        monkeypatch.setattr(threading.Event, "wait", self._wait)

    def _wait(self, seconds: float) -> None:
        self.now += seconds

    def stop_for(self, seconds: float) -> None:
        self.back_at = self.now + seconds

    def open_connection(self) -> object:
        self.attempts += 1
        if self.now < self.back_at:
            raise psycopg2.OperationalError("the database system is starting up")
        return self.connection


def test_a_query_waits_for_a_server_that_restarts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    postgres, server = _RestartingServer(monkeypatch), base.Server()
    server.connect(postgres.open_connection)

    postgres.stop_for(4)
    started = postgres.now

    assert server.connect(postgres.open_connection) is postgres.connection
    assert postgres.now - started == pytest.approx(4)


def test_a_lasting_outage_is_waited_out_once_for_all_queries(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    postgres, server = _RestartingServer(monkeypatch), base.Server()
    server.connect(postgres.open_connection)
    postgres.stop_for(60)

    with pytest.raises(psycopg2.OperationalError):
        server.connect(postgres.open_connection)
    assert postgres.now == pytest.approx(1000 + base.OUTAGE_SECONDS)
    attempts = postgres.attempts
    with pytest.raises(psycopg2.OperationalError):
        server.connect(postgres.open_connection)
    assert postgres.attempts == attempts + 1, "the next one fails at once"

    postgres.back_at = postgres.now
    server.connect(postgres.open_connection)
    postgres.stop_for(4)
    assert server.connect(postgres.open_connection), "the next outage is a new one"


def test_a_query_stops_waiting_although_others_connect_now_and_then(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    postgres, server = _RestartingServer(monkeypatch), base.Server()
    server.connect(postgres.open_connection)

    def refused_to_this_one_only() -> object:
        server.connect(object)
        raise psycopg2.OperationalError("sorry, too many clients already")

    with pytest.raises(psycopg2.OperationalError):
        server.connect(refused_to_this_one_only)
    assert postgres.now == pytest.approx(1000 + base.OUTAGE_SECONDS)


def test_a_server_that_never_answered_fails_at_once(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A wrong password does not become right by waiting."""
    postgres = _RestartingServer(monkeypatch)
    postgres.stop_for(4)

    with pytest.raises(psycopg2.OperationalError):
        base.Server().connect(postgres.open_connection)

    assert postgres.attempts == 1
