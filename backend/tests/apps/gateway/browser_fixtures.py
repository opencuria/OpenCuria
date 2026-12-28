"""A browser's WebSocket that stays open until the ingress closes it."""

from __future__ import annotations

import asyncio

from apps.gateway.proxy import ASGIMessage
from config.routing import ASGIApp


class BrowserSocket:
    """One open WebSocket on an ASGI ingress; *sent* is what the browser gets."""

    def __init__(self) -> None:
        self.sent: list[ASGIMessage] = []
        self._inbox: asyncio.Queue[ASGIMessage] = asyncio.Queue()
        self._accepted = asyncio.Event()

    async def open(
        self,
        app: ASGIApp,
        path: str,
        headers: list[tuple[bytes, bytes]],
        *,
        scheme: str = "ws",
    ) -> asyncio.Task[None]:
        """Connect to *path*; return the running connection once it is accepted."""
        self._inbox.put_nowait({"type": "websocket.connect"})
        scope: ASGIMessage = {
            "type": "websocket",
            "scheme": scheme,
            "path": path,
            "raw_path": path.encode(),
            "query_string": b"",
            "headers": headers,
            "subprotocols": [],
            "extensions": {"websocket.http.response": {}},
        }

        async def serve() -> None:
            await app(scope, self._inbox.get, self._send)

        connection = asyncio.create_task(serve())
        await asyncio.wait_for(self._accepted.wait(), 5)
        return connection

    async def _send(self, message: ASGIMessage) -> None:
        """Note *message* and answer a close as a browser does."""
        self.sent.append(message)
        if message["type"] == "websocket.accept":
            self._accepted.set()
        elif message["type"] == "websocket.close":
            self._inbox.put_nowait(
                {"type": "websocket.disconnect", "code": message["code"]}
            )
