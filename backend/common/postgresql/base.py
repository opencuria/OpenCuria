"""Django's PostgreSQL backend whose connections outlive the request they served.

Django handles every ASGI request in a thread of its own and connections belong
to threads, so ``CONN_MAX_AGE`` never finds one to reuse: each request opens and
authenticates a connection, which costs more than most of its queries. Healthy
connections are parked here when a request ends and taken by the next one.
A request that finds none opens its own, so nothing ever waits for a connection.

Only the end of a request parks. ``close()`` closes as always, which the
scheduler relies on: its advisory lock ends with its connection.

Threads that serve no requests, such as the execution worker's, have no such end.
They replace a connection the server ended at their next query.
"""

from __future__ import annotations

import select
import threading
import time
from collections import deque
from dataclasses import dataclass
from typing import Protocol

from django.db.backends.postgresql import base
from typing_extensions import override

# Django loads the backend by its dotted path (DATABASES).
__all__ = ["DatabaseWrapper"]

#: Connections kept open for the next requests; a burst closes the others.
MAX_PARKED = 8
#: Parked connections older than this are closed, not reused.
MAX_PARKED_SECONDS = 60.0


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


@dataclass(frozen=True)
class _Parked:
    database: str
    connection: Connection
    since: float

    def is_usable(self, database: str) -> bool:
        """Return whether *database* requests may use the connection."""
        if (
            self.database != database
            or time.monotonic() - self.since > MAX_PARKED_SECONDS
        ):
            return False
        # The server only sends something unasked when it ends a connection.
        poller = select.poll()
        poller.register(self.connection.fileno(), select.POLLIN)
        return not poller.poll(0)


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


_connections = ParkedConnections()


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
        return parked or super().get_new_connection(conn_params)

    @override
    def ensure_connection(self) -> None:
        """Reconnect if an earlier query found that the server ended the connection.

        Django does so only between requests. A transaction is never continued on
        another connection.
        """
        if (
            self.connection is not None
            and self.connection.closed
            and not self.in_atomic_block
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
        if self.connection is not None and self.connection.closed:
            self.close()
        super().close_if_unusable_or_obsolete()
        if self.connection is not None:
            connection, self.connection = self.connection, None
            _connections.park(self._database, connection)
