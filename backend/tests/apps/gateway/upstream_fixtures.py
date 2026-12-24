"""The upstream of a local process the gateway tests forward to.

A real local aiohttp server plays the workspace process; a socket-backed
byte stream stands in for the runner's workspace TCP stream.
"""

from __future__ import annotations

import asyncio
import contextlib
import uuid
from collections.abc import AsyncIterator
from typing import Any

import pytest
from aiohttp import WSMsgType, web
from typing_extensions import override

from apps.gateway.http1 import KeptStream
from apps.gateway.proxy import Upstream
from apps.harness.access.base import WorkspaceByteStream

#: A base path an ingress maps to ``/`` of the process (the app gateway's).
BASE = "/ws/app-backends/7b0c4f1e-3c39-4d4e-8f1e-111111111111/api/80"


def upstream_for(
    port: int,
    *,
    public_host: str = "api.opencuria.local",
    base_path: str = BASE,
    **filters: Any,
) -> Upstream:
    async def open_stream() -> WorkspaceByteStream:
        reader, writer = await asyncio.open_connection("127.0.0.1", port)
        return SocketStream(reader, writer)

    return Upstream(
        open_stream=open_stream,
        port=port,
        public_host=public_host,
        base_path=base_path,
        **filters,
    )


#: The streams of the running test: a gateway keeps connections for a moment.
_OPENED: list[SocketStream] = []


async def close_streams() -> None:
    """Close what the test's gateway still keeps, before its loop ends."""
    while _OPENED:
        writer = _OPENED.pop().writer
        writer.close()
        with contextlib.suppress(ConnectionError):
            await writer.wait_closed()


class SocketStream(WorkspaceByteStream):
    """A workspace byte stream over a real local TCP connection."""

    def __init__(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter):
        super().__init__("ws-1", uuid.uuid4().hex)
        self.reader, self.writer = reader, writer
        _OPENED.append(self)

    @property
    @override
    def idle(self) -> bool:
        # StreamReader has no public way to ask for unread data.
        unread = bool(vars(self.reader)["_buffer"])
        return not (unread or self.reader.at_eof() or self.writer.is_closing())

    async def receive(self) -> bytes:
        return await self.reader.read(65536)

    async def send(self, data: bytes) -> None:
        self.writer.write(data)
        await self.writer.drain()

    async def send_eof(self) -> None:
        self.writer.write_eof()

    async def aclose(self) -> None:
        self.writer.close()

    async def wait_closed(self) -> int | None:
        return None


class KeptSocketStream(SocketStream, KeptStream):
    """A new connection of a pool that never keeps any."""

    @override
    def keep(self) -> None:
        self.writer.close()


class Process:
    """A local HTTP server standing in for a workspace process.

    It records what it saw: requests, a closed event stream and its port.
    """

    def __init__(self) -> None:
        self.requests: list[dict[str, Any]] = []
        self.stream_closed = asyncio.Event()
        self.port = 0

    async def echo(self, request: web.Request) -> web.Response:
        body = await request.read()
        self.requests.append(
            {
                "method": request.method,
                "path_qs": request.path_qs,
                "headers": dict(request.headers),
                "body": body,
            }
        )
        return web.json_response({"ok": True}, headers={"X-Upstream": "yes"})

    async def events(self, request: web.Request) -> web.StreamResponse:
        response = web.StreamResponse(headers={"Content-Type": "text/event-stream"})
        await response.prepare(request)
        try:
            for index in range(1000):
                await response.write(f"data: {index}\n\n".encode())
                await asyncio.sleep(0.02)
        except (ConnectionResetError, RuntimeError):
            self.stream_closed.set()
        finally:
            self.stream_closed.set()
        return response

    @staticmethod
    async def chunks(request: web.Request) -> web.StreamResponse:
        response = web.StreamResponse()
        await response.prepare(request)
        for part in (b"one,", b"two,", b"three"):
            await response.write(part)
        await response.write_eof()
        return response

    @staticmethod
    async def login(request: web.Request) -> web.Response:
        raise web.HTTPFound(
            "/home",
            headers={"Set-Cookie": "sid=42; Path=/; Domain=localhost; HttpOnly"},
        )

    async def page(self, request: web.Request) -> web.Response:
        self.requests.append(
            {
                "method": request.method,
                "path_qs": request.path_qs,
                "headers": dict(request.headers),
                "body": b"",
            }
        )
        return web.Response(
            text="<!doctype html><html><head><title>t</title></head><body>hi</body></html>",
            content_type="text/html",
            headers={
                "X-Frame-Options": "DENY",
                "Content-Security-Policy": "default-src 'self'; frame-ancestors 'none'",
                "Set-Cookie": "app=1; Path=/",
            },
        )

    async def socket(self, request: web.Request) -> web.WebSocketResponse:
        self.requests.append(
            {
                "method": request.method,
                "path_qs": request.path_qs,
                "headers": dict(request.headers),
                "body": b"",
            }
        )
        ws = web.WebSocketResponse(protocols=("chat",))
        await ws.prepare(request)
        async for message in ws:
            if message.type == WSMsgType.TEXT:
                await ws.send_str(f"echo:{message.data}")
            elif message.type == WSMsgType.BINARY:
                await ws.send_bytes(message.data[::-1])
        return ws

    def application(self) -> web.Application:
        app = web.Application()
        app.add_routes(
            [
                web.route("*", "/echo", self.echo),
                web.get("/events", self.events),
                web.get("/chunks", self.chunks),
                web.get("/login", self.login),
                web.get("/page", self.page),
                web.get("/socket", self.socket),
            ]
        )
        return app


@pytest.fixture
async def workspace_process() -> AsyncIterator[Process]:
    seen = Process()
    runner = web.AppRunner(seen.application())
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    seen.port = runner.addresses[0][1]
    yield seen
    await close_streams()
    await runner.cleanup()
