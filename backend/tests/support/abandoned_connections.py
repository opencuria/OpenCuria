"""Close the database connections that outlive the thread or event loop using them.

Django keeps a connection per thread and, in an event loop, per context. Tests
end both, but the connection stays open until the garbage collector finds it, or
longer if a captured log record refers to it. Enough of them use up the server's
connections, and a single one keeps PostgreSQL from dropping the test database.
The root conftest closes those of :data:`ABANDONED_CONNECTIONS` after every test.
"""

from __future__ import annotations

import asyncio
import threading
from collections.abc import Callable
from typing import Protocol
from weakref import WeakKeyDictionary


class Connection(Protocol):
    """What closing needs of a driver connection."""

    def close(self) -> None:
        """Close the connection; closing it again changes nothing."""
        ...


class Wrapper(Protocol):
    """What opening tells of Django's wrapper around a driver connection."""

    @property
    def connection(self) -> Connection:
        """Return the driver connection."""
        ...


def _current_user_ended() -> Callable[[], bool]:
    """Return a check whether the running event loop, or else thread, ended."""
    try:
        return asyncio.get_running_loop().is_closed
    except RuntimeError:
        thread = threading.current_thread()
        return lambda: not thread.is_alive()


class AbandonedConnections:
    """The open connections of this process with what tells that their user ended."""

    def __init__(self) -> None:
        """Start without connections."""
        self._opened: WeakKeyDictionary[Connection, Callable[[], bool]] = (
            WeakKeyDictionary()
        )

    def opened(self, *, connection: Wrapper, **_signal: object) -> None:
        """Remember who opened a connection (``connection_created`` receiver)."""
        self._opened[connection.connection] = _current_user_ended()

    def close(self) -> None:
        """Close the connections whose thread or event loop ended."""
        for connection, user_ended in list(self._opened.items()):
            if user_ended():
                connection.close()
                del self._opened[connection]


ABANDONED_CONNECTIONS = AbandonedConnections()
