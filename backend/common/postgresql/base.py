"""Django's PostgreSQL backend whose connections outlive the request they served.

Django handles every ASGI request in a thread of its own and connections belong
to threads, so ``CONN_MAX_AGE`` never finds one to reuse: each request opens and
authenticates a connection, which costs more than most of its queries. Healthy
connections are parked here when a request ends and taken by the next one.
A request that finds none opens its own, so nothing ever waits for a connection.

Only the end of a request, or of a :func:`~common.postgresql.threads.database_thread`,
parks. ``close()`` closes as always, which the scheduler relies on: its advisory lock
ends with its connection.

Threads that serve no requests, such as those of the execution worker's jobs, have no
such end. They replace a connection the server ended at their next query.

A database that restarts is back within seconds. Connecting waits for it that long, so
its restart delays the requests and runs that had no query under way, and ends none.
"""

from __future__ import annotations

import select
import threading
import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass
from typing import Protocol, TypeVar

import psycopg2
from django.db.backends.postgresql import base
from typing_extensions import override

# Django loads the backend by its dotted path (DATABASES).
__all__ = ["DatabaseWrapper"]

#: Connections kept open for the next requests; a burst closes the others.
MAX_PARKED = 8
#: Parked connections older than this are closed, not reused.
MAX_PARKED_SECONDS = 60.0
#: How long connecting waits for a server that answered this process before.
OUTAGE_SECONDS = 10.0
RETRY_SECONDS = 0.25

_Opened = TypeVar("_Opened")


class Connection(Protocol):
    """What parking needs of a driver connection."""

    @property
    def closed(self) -> int:
        """Return nonzero once the driver noticed that the connection ended."""
        ...

    def fileno(self) -> int:
        """Return the socket's file descriptor."""
        ...

    def close(self) -> None:
        """Close the connection."""
        ...


def _has_ended(connection: Connection) -> bool:
    """Return whether an idle connection has ended."""
    if connection.closed:
        return True
    # The server only sends something unasked when it ends a connection.
    poller = select.poll()
    poller.register(connection.fileno(), select.POLLIN)
    return bool(poller.poll(0))


@dataclass(frozen=True)
class _Parked:
    database: str
    connection: Connection
    since: float

    def is_usable(self, database: str) -> bool:
        """Return whether *database* requests may use the connection."""
        return (
            self.database == database
            and time.monotonic() - self.since <= MAX_PARKED_SECONDS
            and not _has_ended(self.connection)
        )


class ParkedConnections:
    """Idle connections of this process, the last used first."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._parked: deque[_Parked] = deque()

    def take(self, database: str) -> Connection | None:
        """Return an open connection to *database*, if one is parked."""
        while (parked := self._pop()) is not None:
            if parked.is_usable(database):
                return parked.connection
            parked.connection.close()
        return None

    def park(self, database: str, connection: Connection) -> None:
        """Keep *connection* for a later request; close the ones not needed."""
        parked = _Parked(database, connection, since=time.monotonic())
        surplus: list[_Parked] = []
        with self._lock:
            self._parked.append(parked)
            while self._parked and (
                len(self._parked) > MAX_PARKED
                or parked.since - self._parked[0].since > MAX_PARKED_SECONDS
            ):
                surplus.append(self._parked.popleft())
        for unneeded in surplus:
            unneeded.connection.close()

    def _pop(self) -> _Parked | None:
        with self._lock:
            return self._parked.pop() if self._parked else None


class Server:
    """The database server as this process last met it.

    All threads share the time it has been away: once that is over, nobody waits any
    longer, and an outage that lasts fails every query at once.
    """

    def __init__(self) -> None:
        self._answered = False
        self._away_since: float | None = None
        self._pause = threading.Event()  # Never set: only the calling thread waits.

    def connect(self, open_connection: Callable[[], _Opened]) -> _Opened:
        """Open a connection, waiting for a server that is away for a moment.

        Raises:
            psycopg2.OperationalError: When the server never answered, which waiting
                does not change, or stayed away.
        """
        deadline = time.monotonic() + OUTAGE_SECONDS
        while True:
            try:
                connection = open_connection()
            except psycopg2.OperationalError:
                now = time.monotonic()
                if self._away_since is None:
                    self._away_since = now
                away_until = self._away_since + OUTAGE_SECONDS
                if not self._answered or now >= min(deadline, away_until):
                    raise
                self._pause.wait(RETRY_SECONDS)
            else:
                self._answered = True
                self._away_since = None
                return connection


_connections = ParkedConnections()
_server = Server()


class DatabaseWrapper(base.DatabaseWrapper):
    """PostgreSQL backend that parks healthy connections between requests."""

    @property
    def _database(self) -> str:
        """Identify the database, which tests switch at runtime."""
        return "/".join(
            str(self.settings_dict[key]) for key in ("HOST", "PORT", "NAME", "USER")
        )

    @override
    def get_new_connection(self, conn_params: dict[str, object]) -> Connection:
        """Return a parked connection, or open one."""
        parked = _connections.take(self._database)
        open_connection = super().get_new_connection
        return parked or _server.connect(lambda: open_connection(conn_params))

    @override
    def ensure_connection(self) -> None:
        """Replace a connection the server ended.

        Django does so only between requests. A transaction is never continued on
        another connection.
        """
        if (
            self.connection is not None
            and not self.in_atomic_block
            and _has_ended(self.connection)
        ):
            self.close()
        super().ensure_connection()

    @override
    def close_if_unusable_or_obsolete(self) -> None:
        """Park the connection of an ended request unless Django closed it.

        Django closes connections that failed, were left in a transaction or
        reached ``CONN_MAX_AGE``. A connection the server ended is closed first:
        Django's check would open another one only to look at it.
        """
        if self.connection is not None and _has_ended(self.connection):
            self.close()
        super().close_if_unusable_or_obsolete()
        if self.connection is not None:
            connection, self.connection = self.connection, None
            _connections.park(self._database, connection)
