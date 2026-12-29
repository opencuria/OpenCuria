"""A real HTTP server that plays the project's releases on GitHub."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncGenerator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass, field


def pointer(version: object, **fields: object) -> bytes:
    """Return the pointer file that names *version*."""
    document = {"schema": 1, "channel": "main", "version": version, "stops": []}
    return json.dumps({**document, **fields}).encode()


def http_answer(body: bytes, *, status: str = "200 OK", headers: str = "") -> bytes:
    """Return one whole HTTP answer."""
    head = f"HTTP/1.1 {status}\r\nContent-Length: {len(body)}\r\n{headers}\r\n"
    return head.encode() + body


Handler = Callable[[asyncio.StreamWriter], Awaitable[None]]


@dataclass
class ReleaseServer:
    """What it answers, and the requests as they arrived."""

    answer: bytes | Handler = b""
    requests: list[str] = field(default_factory=list)
    address: str = ""

    async def handle(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        """Note one request and answer it."""
        try:
            self.requests.append((await reader.readuntil(b"\r\n\r\n")).decode())
            if callable(self.answer):
                await self.answer(writer)
            else:
                writer.write(self.answer)
                await writer.drain()
        except ConnectionError:
            pass  # The client gave up.
        finally:
            writer.close()


@asynccontextmanager
async def release_server() -> AsyncGenerator[ReleaseServer]:
    """Serve on a free port of this machine."""
    releases = ReleaseServer()
    server = await asyncio.start_server(releases.handle, "127.0.0.1", 0)
    async with server:
        port = server.sockets[0].getsockname()[1]
        releases.address = f"http://127.0.0.1:{port}"
        yield releases
