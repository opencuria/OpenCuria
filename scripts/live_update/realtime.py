"""The realtime connection of an app: Socket.IO, and it comes back after every break."""

from __future__ import annotations

import contextlib
import itertools
import json
import secrets
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import cast

from live_update.api import Api, Json
from live_update.tools import CLOCK, wait_for
from live_update.websocket import ClosedError, WebSocket

_PATH = "/ws/runner/?EIO=4&transport=websocket"
_NAMESPACE = "/frontend"
#: Seconds until the next attempt, after the first one that comes at once.
_PAUSES = (1.0, 2.0, 4.0)
_HANDSHAKE = 15


@dataclass(frozen=True)
class Gap:
    """A time without a connection."""

    at: float
    seconds: float
    reason: str


class Realtime:
    """A connection to the namespace of the apps, held by a thread of its own."""

    def __init__(
        self,
        api: Api,
        on_event: Callable[[str, Json], None],
        on_connect: Callable[[], None],
    ) -> None:
        self._api, self._on_event, self._on_connect = api, on_event, on_connect
        #: The times without a connection, and the attempts that failed in them.
        self.gaps: list[Gap] = []
        self.failures: list[str] = []
        self._socket: WebSocket | None = None
        #: What waits for the answer to an event, by the number of the event.
        self._unanswered: dict[int, Callable[[], None]] = {}
        self._numbers = itertools.count(1)
        self._sending = threading.Lock()
        self._over = threading.Event()
        self._thread = threading.Thread(target=self._hold, daemon=True)

    def open(self) -> None:
        """Connect and stay connected until ``close``."""
        self._thread.start()
        wait_for("a realtime connection", self.is_open, 60, seen=lambda: self.failures)

    def is_open(self) -> bool:
        """Whether there is a connection now."""
        return self._socket is not None

    def close(self) -> None:
        """End the connection for good."""
        self._over.set()
        if self._socket is not None:
            self._socket.close()
        self._thread.join(_HANDSHAKE)

    def emit(
        self, event: str, data: Json, answered: Callable[[], None] | None = None
    ) -> bool:
        """Send an event; False without a connection that takes it.

        ``answered`` is called when the server has handled the event.
        """
        connection = self._socket
        if connection is None:
            return False
        number: int | str = ""
        if answered is not None:
            number = next(self._numbers)
            self._unanswered[number] = answered
        try:
            self._put(connection, f"42{_NAMESPACE},{number}{json.dumps([event, data])}")
        except OSError:
            return False
        return True

    def _put(self, connection: WebSocket, packet: str) -> None:
        with self._sending:
            connection.send(packet)

    def _hold(self) -> None:
        """Connect, listen until the end of the connection, and start over."""
        lost_at, reason, tries = time.time(), "", 0
        while not self._over.is_set():
            try:
                connection, patience = self._connect()
            except OSError as problem:
                self.failures.append(f"{time.time():.1f} {problem}")
                CLOCK.wait(_PAUSES[min(tries, len(_PAUSES) - 1)])
                tries += 1
                continue
            if reason:
                self.gaps.append(Gap(lost_at, time.time() - lost_at, reason))
            self._unanswered.clear()
            tries, self._socket = 0, connection
            self._on_connect()
            reason = self._listen(connection, patience)
            self._socket, lost_at = None, time.time()
            connection.close()
            # All apps lose their connection at once and do not come back at once.
            CLOCK.wait(secrets.SystemRandom().uniform(0.2, 1.5))

    def _connect(self) -> tuple[WebSocket, float]:
        """Return a connection to the namespace and how long it may be silent."""
        connection = WebSocket(self._api.host, self._api.port, _PATH)
        try:
            opening = cast(
                "dict[str, float]", json.loads(connection.receive(_HANDSHAKE)[1:])
            )
            token = json.dumps({"token": self._api.account.access})
            connection.send(f"40{_NAMESPACE},{token}")
            answer = connection.receive(_HANDSHAKE)
            while answer == "2":
                connection.send("3")
                answer = connection.receive(_HANDSHAKE)
            if not answer.startswith(f"40{_NAMESPACE}"):
                # Its token may be over; a request gets a new one.
                self._api.get("/auth/me/")
                raise ClosedError(f"The namespace refused: {answer[:200]}")
        except BaseException:
            connection.close()
            raise
        return connection, (opening["pingInterval"] + opening["pingTimeout"]) / 1000

    def _listen(self, connection: WebSocket, patience: float) -> str:
        """Hand on events until the connection ends; returns why it did."""
        restarting = ""
        while True:
            try:
                packet = connection.receive(patience)
            except OSError as problem:
                return restarting or f"{type(problem).__name__}: {problem}"
            if packet == "2":
                with contextlib.suppress(OSError):
                    self._put(connection, "3")
            elif packet.startswith(f"41{_NAMESPACE}"):
                return restarting or "the server disconnected this client"
            elif packet.startswith(f"42{_NAMESPACE},"):
                event, *data = json.loads(packet[len(_NAMESPACE) + 3 :])
                if event == "server:restarting":
                    restarting = "the server restarts"
                self._on_event(event, cast("Json", data[0] if data else {}))
            elif packet.startswith(f"43{_NAMESPACE},"):
                number = packet[len(_NAMESPACE) + 3 :].partition("[")[0]
                self._unanswered.pop(int(number))()
