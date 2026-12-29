"""SIGTERM ends the API server in time, whatever its clients are waiting for."""

from __future__ import annotations

import asyncio
import json
import signal
import time
from collections.abc import AsyncIterator
from contextlib import AsyncExitStack
from pathlib import Path

import httpx
import pytest
import websockets
from asgiref.sync import sync_to_async

from tests.apps.harness.support.helpers import poll_until
from tests.support.api_server import (
    WIRE,
    ApiServer,
    World,
    build_world,
    open_browser,
    open_runner,
)
from tests.support.redis_server import RedisServer, redis_available


@pytest.fixture
async def world(transactional_db: None) -> World:
    return await sync_to_async(build_world)()


@pytest.fixture
async def api(world: World, tmp_path: Path) -> AsyncIterator[ApiServer]:
    if not redis_available():
        pytest.skip("redis-server is required for the API server")
    redis = RedisServer()
    server = ApiServer(tmp_path, redis.url)
    await redis.start()
    try:
        await server.start()
        yield server
    finally:
        await server.stop()
        await redis.stop()


# --- The clients ----------------------------------------------------------------------


async def open_desktop(
    sockets: AsyncExitStack, api: ApiServer, world: World
) -> websockets.ClientConnection:
    """Open the desktop's stream as soon as the runner's report is known."""
    opened: list[websockets.ClientConnection] = []

    async def accepted() -> bool:
        try:
            wire = await api.websocket(
                f"/ws/desktop/{world.workspace.id}/websockify",
                Cookie=f"desktop_auth={world.desktop_cookie}",
            )
        except websockets.InvalidStatus:
            return False
        opened.append(await sockets.enter_async_context(wire))
        return True

    await poll_until(accepted, within=10, interval=0.1)
    return opened[0]


async def open_phone(http: httpx.AsyncClient, world: World) -> asyncio.Task[str]:
    """Return the waiting request of a client without WebSockets."""
    opened = (await http.get(f"{WIRE}polling")).text
    path = f"{WIRE}polling&sid={json.loads(opened[1:])['sid']}"
    await http.post(path, content=f"40/frontend,{json.dumps({'token': world.token})}")
    assert (await http.get(path)).text.startswith("40/frontend,")

    async def wait() -> str:
        return (await http.get(path)).text

    return asyncio.create_task(wait())


async def wait_for_chat(http: httpx.AsyncClient, world: World) -> httpx.Response:
    """Ask for a chat that goes on for as long as the call may take."""
    return await http.post(
        "/api/v1/mcp",
        headers={**world.api_key, "Accept": "application/json, text/event-stream"},
        json={
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {
                "name": "chat_read",
                "arguments": {"chat_id": world.chat_id, "wait_seconds": 60},
            },
        },
    )


class SlowRequest:
    """A request that is still on its way when the server is told to end."""

    BODY = b'{"email": "nobody@example.com", "password": "wrong"}'

    def __init__(self, api: ApiServer) -> None:
        self._port = api.port

    async def begin(self) -> None:
        self._reader, self._writer = await asyncio.open_connection(
            "127.0.0.1", self._port
        )
        self._writer.write(
            b"POST /api/v1/auth/login/ HTTP/1.1\r\nHost: 127.0.0.1\r\n"
            b"Content-Type: application/json\r\n"
            b"Content-Length: %d\r\n\r\n" % len(self.BODY) + self.BODY[:10]
        )
        await self._writer.drain()

    async def finish(self) -> str:
        """Send the rest; return the status line."""
        self._writer.write(self.BODY[10:])
        answer = await self._reader.readline()
        self._writer.close()
        return answer.decode()


# --- The end --------------------------------------------------------------------------


async def test_sigterm_ends_the_server_whatever_its_clients_wait_for(
    api: ApiServer, world: World
) -> None:
    async with AsyncExitStack() as sockets:
        http = await sockets.enter_async_context(api.http)
        browser = await open_browser(sockets, api, world.token)
        runner = await open_runner(sockets, api, world)
        desktop = await open_desktop(sockets, api, world)
        polling = await open_phone(http, world)
        chat = asyncio.create_task(wait_for_chat(http, world))
        slow = SlowRequest(api)
        await slow.begin()
        await asyncio.sleep(0.5)
        assert not polling.done()
        assert not chat.done(), chat.result().text

        told = time.monotonic()
        api.process.send_signal(signal.SIGTERM)

        # Every connection ends by itself: its client connects again right away.
        assert await asyncio.wait_for(browser.listening, 5) == 1012
        assert browser.heard[-1] == ["server:restarting", {}]
        assert await asyncio.wait_for(runner.listening, 5) == 1012
        assert not any(event[0] == "server:restarting" for event in runner.heard)
        await asyncio.wait_for(desktop.wait_closed(), 5)
        assert desktop.close_code == 1012
        assert "server:restarting" in await asyncio.wait_for(polling, 5)
        # What was asked before gets its answer.
        assert " 401 " in await asyncio.wait_for(slow.finish(), 5)
        answer = await asyncio.wait_for(chat, 5)
        assert answer.json()["result"]["isError"] is False
        assert '"state": "running"' in answer.text.replace("\\", "")

        code = await asyncio.wait_for(api.process.wait(), 10)

    assert code == -signal.SIGTERM
    assert time.monotonic() - told < 10
    log = api.log.read_text()
    assert "Application shutdown complete" in log
    assert "Traceback" not in log
    assert "Cancel" not in log
