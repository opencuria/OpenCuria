"""The Socket.IO client to the backend, and when it asks for a lost connection."""

from __future__ import annotations

import asyncio
import random
import time

import socketio
from typing_extensions import Unpack, override

from src.generated import realtime_runner as protocol

#: Seconds one attempt gets, until the backend accepted the runner: right after a
#: restart and with a busy database that is no matter of milliseconds.
CONNECT_TIMEOUT = 30.0
#: Seconds between two attempts: at first, and at most.
_FIRST_PAUSE = 1.0
_LONGEST_PAUSE = 30.0
#: Seconds after which a connection counts as the end of an outage.
_STABLE_SECONDS = 60.0
#: Spreads the runners that lost their backend at the same moment.
_JITTER = random.SystemRandom()


class BoundedPacket(socketio.packet.Packet):
    """Socket.IO packet that refuses to encode beyond the shared frame limit.

    The backend closes a connection on an oversized message, which would drop
    every session of this runner. Encoding raises ``ValueError`` instead, so
    only the emitting request fails and its handler reports the error.
    """

    @override
    def encode(self) -> str | bytes | list[str | bytes]:
        """Encode like python-socketio, then enforce the frame limit."""
        encoded: str | bytes | list[str | bytes] = super().encode()
        protocol.check_frame_size(encoded)
        return encoded


class BackendClient(socketio.AsyncClient):
    """Socket.IO client for one connection at a time; its owner connects again.

    The library's own attempts give the backend a second to accept, and end for
    good on answers it does not expect, as a proxy without its backend has them.
    """

    def __init__(self) -> None:
        super().__init__(
            reconnection=False,
            logger=False,
            serializer=BoundedPacket,
            # Engine.IO clients have no ``max_http_buffer_size``. Larger payloads
            # travel as chunk events.
            websocket_extra_options={"max_msg_size": protocol.SOCKETIO_MAX_FRAME_BYTES},
        )

    @override
    async def connect(
        self, url: str, **options: Unpack[socketio.ConnectOptions]
    ) -> None:
        """Connect, reporting every failure as ``ConnectionError``."""
        options["wait_timeout"] = CONNECT_TIMEOUT
        try:
            await asyncio.wait_for(super().connect(url, **options), CONNECT_TIMEOUT)
        except Exception as exc:
            # What is left of the attempt would refuse the next one.
            await self.eio.disconnect()
            if isinstance(exc, socketio.exceptions.ConnectionError):
                raise
            raise socketio.exceptions.ConnectionError(
                f"Connection error: {type(exc).__name__}"
            ) from exc

    @override
    async def wait(self) -> None:
        """Wait for the end of the connection.

        A cancelled wait would cancel the read loop, which ``disconnect`` needs.
        """
        await asyncio.shield(self.eio.wait())


class Outage:
    """How long the backend is away, for the pause until the next attempt.

    A tenth of that time: who only restarts is found again within seconds, who is
    away for long is not hammered. Neither is one that accepts and lets go at once.
    """

    def __init__(self) -> None:
        self._since = time.monotonic()
        self._connected_at = self._since

    def connected(self) -> None:
        """Note that there is a connection."""
        self._connected_at = time.monotonic()

    def lost(self) -> None:
        """Note that the connection ended."""
        now = time.monotonic()
        if now - self._connected_at >= _STABLE_SECONDS:
            self._since = now

    def pause(self) -> float:
        """Return the seconds until the next attempt."""
        away = time.monotonic() - self._since
        longest = min(max(away / 10, _FIRST_PAUSE), _LONGEST_PAUSE)
        return _JITTER.uniform(longest / 2, longest)
