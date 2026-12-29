"""Socket.IO clients of a server in this process, over the real protocol."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncGenerator
from typing import Any

import socketio
from asgiref.testing import ApplicationCommunicator
from socketio.async_pubsub_manager import AsyncPubSubManager
from typing_extensions import override


class SharedEvents:
    """What the servers of several processes share through Redis, without it."""

    def __init__(self) -> None:
        self.listeners: list[asyncio.Queue[str]] = []

    def server(self) -> socketio.AsyncServer:
        """Return the server of one more process."""
        return socketio.AsyncServer(
            async_mode="asgi", client_manager=_SharingManager(self)
        )


class _SharingManager(AsyncPubSubManager):
    name = "shared-events"

    def __init__(self, events: SharedEvents) -> None:
        super().__init__(channel="shared-events")
        self._events = events

    @override
    async def _publish(self, data: dict[str, Any]) -> None:
        message = json.dumps(data)
        for listener in self._events.listeners:
            listener.put_nowait(message)

    @override
    async def _listen(self) -> AsyncGenerator[str]:
        messages: asyncio.Queue[str] = asyncio.Queue()
        self._events.listeners.append(messages)
        while True:
            yield await messages.get()


class SocketIoClient:
    """A client on a WebSocket of its own, in one namespace."""

    def __init__(
        self, server: socketio.AsyncServer, namespace: str = "/", auth: object = None
    ) -> None:
        """Prepare a client that authenticates with *auth*."""
        self._namespace = "" if namespace == "/" else f"{namespace},"
        self._auth = "" if auth is None else json.dumps(auth)
        self._socket = ApplicationCommunicator(
            socketio.ASGIApp(server),
            {
                "type": "websocket",
                "path": "/socket.io/",
                "query_string": b"EIO=4&transport=websocket",
                "headers": [(b"upgrade", b"websocket"), (b"connection", b"upgrade")],
            },
        )
        self.sid = ""

    async def start(self) -> None:
        """Connect; ``sid`` is empty when the server refuses the client."""
        await self._socket.send_input({"type": "websocket.connect"})
        assert (await self._socket.receive_output(2))["type"] == "websocket.accept"
        assert (await self._socket.receive_output(2))["text"].startswith("0{")
        await self.say(f"40{self._namespace}{self._auth}")
        answer = await self.packet()
        if answer.startswith("40"):
            self.sid = json.loads(answer.removeprefix(f"40{self._namespace}"))["sid"]

    async def stop(self) -> None:
        """Lose the connection."""
        await self._socket.send_input({"type": "websocket.disconnect", "code": 1000})
        await self._socket.wait(2)

    async def say(self, text: str) -> None:
        """Send one packet."""
        await self._socket.send_input({"type": "websocket.receive", "text": text})

    async def packet(self) -> str:
        """Return the next packet the server sends."""
        output = await self._socket.receive_output(3)
        return str(output["text"])

    async def emit(self, event: str, data: object) -> None:
        """Send an event."""
        await self.say(f"42{self._namespace}{json.dumps([event, data])}")

    async def hears(self) -> list[Any]:
        """Return the next event the client gets."""
        text = await self.packet()
        event: list[Any] = json.loads(text.removeprefix(f"42{self._namespace}"))
        return event

    async def hears_nothing(self, within: float = 0.1) -> bool:
        """Whether nothing arrives for a while."""
        await asyncio.sleep(within)
        return bool(await self._socket.receive_nothing(timeout=0.01))
