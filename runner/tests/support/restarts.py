"""One runner process after the other for the same guest, state and backend."""

from __future__ import annotations

import asyncio
import base64
import uuid
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, patch

import socketio

from src.config import RunnerSettings
from src.interfaces.websocket.interface import WebSocketInterface
from src.models import WorkspaceInfo
from src.service import WorkspaceService
from tests.support.interface import make_interface
from tests.support.streams import ManagedProcessRuntime

WORKSPACE = uuid.UUID(int=1)


class Backend:
    """Takes what the runner delivers when it is there."""

    def __init__(self) -> None:
        self.away = False
        #: Output of the only stream, by position.
        self.output = bytearray()
        self.repeated = 0
        self.ends: list[dict[str, Any]] = []
        #: Returned instead of a success, for the next calls.
        self.answers: list[object] = []
        self.events: list[tuple[str, dict[str, Any]]] = []

    async def call(self, event: str, payload: dict[str, Any], timeout: float) -> object:
        """Answer a call of the runner."""
        if self.away:
            return None
        answer = self.answers.pop(0) if self.answers else {"ok": True}
        if event == "workspace:stream_closed":
            self.ends.append(payload)
            return answer
        data = base64.b64decode(payload["data"])
        assert payload["position"] <= len(self.output), "output is missing"
        known = len(self.output) - payload["position"]
        self.repeated += known
        self.output += data[known:]
        return answer

    async def emit(self, event: str, payload: dict[str, Any]) -> None:
        """Take an event, or refuse it like a client without a connection."""
        if self.away:
            raise socketio.exceptions.BadNamespaceError("/ is not connected")
        self.events.append((str(event), payload))

    def of(self, event: str) -> list[dict[str, Any]]:
        """Return the payloads of one event in the order they came."""
        return [payload for name, payload in self.events if name == event]


class Runner:
    """The runner of a guest that is this host, with real brokers."""

    def __init__(self, state_dir: Path) -> None:
        self.settings = RunnerSettings(
            state_dir=str(state_dir), stream_shutdown_timeout=5
        )
        self.runtime = ManagedProcessRuntime()
        self.backend = Backend()
        #: What every message of the backend carries.
        self.identity = {"workspace_id": str(WORKSPACE)}
        self._start()

    def _start(self) -> None:
        self.service = WorkspaceService(self.runtime, self.settings)
        self.service.registry._cache[WORKSPACE] = WorkspaceInfo(
            WORKSPACE, "guest", "running"
        )
        self.interface: WebSocketInterface = make_interface(self.service, self.settings)
        self.interface._sio.connected = not self.backend.away
        self.interface._sio.emit = AsyncMock(side_effect=self.backend.emit)
        self.interface._sio.call = AsyncMock(side_effect=self.backend.call)
        self.interface._sio.disconnect = AsyncMock()

    async def kill(self) -> None:
        """End the process as SIGKILL does: nobody says a word to the guest."""
        for client in list(self.runtime._brokers.values()):
            client._drop_connection()
            if client._follower is not None:
                client._follower.cancel()
        self.interface._leaving = True  # Its tasks write nothing any more.
        await self.service.harness._endings.stop()
        await self.service.terminal_manager._endings.stop()
        for terminal in self.service.terminal_manager._terminals.values():
            await terminal.stop_attaching()
        with patch.object(self.service.streams, "record_end", AsyncMock()):
            await self.interface._cancel_running()
        self.interface._operations.journal.close()
        self.runtime._brokers.clear()

    async def stop(self) -> None:
        """End the process as SIGTERM does."""
        await self.interface.stop()
        self.interface._operations.journal.close()

    async def disconnect(self) -> None:
        """Lose the connection to the backend."""
        self.backend.away = True
        self.interface._sio.connected = False
        await self.interface._disconnected()

    async def connect(self) -> None:
        """Bring the connection back."""
        self.backend.away = False
        self.interface._sio.connected = True
        await self.interface._connected()

    async def restart(self, end: Callable[[], Awaitable[None]]) -> None:
        """End the process and start the next one."""
        await end()
        away, self.backend.away = self.backend.away, True
        self._start()
        await self.interface._take_over()
        if not away:
            await self.connect()

    async def ask(self, event: str, **payload: object) -> Any:
        """Deliver a message of the backend; return what its handler answers."""
        handler = self.interface._sio.handlers["/"][event]
        return await asyncio.wait_for(handler({**self.identity, **payload}), 15)
