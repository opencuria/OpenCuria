"""Connections do not outlive the threads and event loops of a test."""

from __future__ import annotations

import asyncio
import threading
from dataclasses import dataclass, field

from tests.support.abandoned_connections import AbandonedConnections


class FakeConnection:
    """A driver connection that knows whether it was closed."""

    closed = False

    def close(self) -> None:
        """Close the connection."""
        self.closed = True


@dataclass
class FakeWrapper:
    """Django's wrapper around a new driver connection."""

    connection: FakeConnection = field(default_factory=FakeConnection)


def _open(connections: AbandonedConnections) -> FakeConnection:
    wrapper = FakeWrapper()
    connections.opened(connection=wrapper, signal=None)
    return wrapper.connection


def test_a_connection_is_closed_once_its_thread_ended():
    connections = AbandonedConnections()
    opened: list[FakeConnection] = []
    may_end = threading.Event()

    def work() -> None:
        opened.append(_open(connections))
        ready.set()
        may_end.wait(timeout=10)

    ready = threading.Event()
    thread = threading.Thread(target=work)
    thread.start()
    assert ready.wait(timeout=10)
    connections.close()
    assert not opened[0].closed

    may_end.set()
    thread.join(timeout=10)
    connections.close()
    assert opened[0].closed


def test_a_connection_opened_in_an_event_loop_is_closed_with_the_loop():
    connections = AbandonedConnections()
    own = _open(connections)

    async def work() -> FakeConnection:
        opened = _open(connections)
        connections.close()
        assert not opened.closed
        return opened

    opened = asyncio.run(work())
    connections.close()

    assert opened.closed
    assert not own.closed
