"""Keep the test suite off the Redis server of ``REDIS_URL``.

A developer machine or CI host may run that Redis; tests use in-process
Socket.IO (root conftest) or start an isolated ``redis-server`` on a free port.
The root conftest installs :data:`GUARD` as an audit hook: a connection to the
``REDIS_URL`` port is refused and recorded, and the test that tried it fails
even if the code under test swallowed the error.
"""

from __future__ import annotations

import errno
import os
from urllib.parse import urlsplit

#: The port of the Redis the backend processes share (``REDIS_URL``).
REDIS_PORT = urlsplit(os.getenv("REDIS_URL", "redis://localhost:6379/0")).port or 6379


class RealRedisGuard:
    """An audit hook refusing and recording socket connections to one port."""

    def __init__(self, port: int) -> None:
        """Guard connections to *port* on any host."""
        self.port = port
        self.attempts: list[object] = []

    def __call__(self, event: str, args: tuple[object, ...]) -> None:
        """Refuse a ``socket.connect`` audit event that targets the port."""
        if event != "socket.connect":
            return
        address = args[1]
        if isinstance(address, tuple) and address[1:2] == (self.port,):
            self.attempts.append(address)
            raise ConnectionRefusedError(
                errno.ECONNREFUSED, "tests never connect to the real Redis"
            )

    def take(self) -> list[object]:
        """Return and forget the refused connection attempts."""
        attempts, self.attempts = self.attempts, []
        return attempts


GUARD = RealRedisGuard(REDIS_PORT)
