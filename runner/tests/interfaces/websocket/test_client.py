"""The client against real loopback servers, also those of a backend in trouble."""

from __future__ import annotations

import asyncio
import itertools
from collections.abc import AsyncGenerator, Awaitable, Callable
from contextlib import asynccontextmanager
from unittest.mock import patch

import pytest
import socketio
from aiohttp import web

from src.interfaces.websocket import client
from src.interfaces.websocket.client import BackendClient, Outage
from tests.support.waiting import eventually


@asynccontextmanager
async def _served(app: web.Application) -> AsyncGenerator[str]:
    """Serve *app* on a free loopback port and return its URL."""
    runner = web.AppRunner(app, shutdown_timeout=0.1)
    await runner.setup()
    await web.TCPSite(runner, "127.0.0.1", 0).start()
    try:
        yield f"http://127.0.0.1:{runner.addresses[0][1]}"
    finally:
        await runner.cleanup()


def _backend(accepts_after: float = 0) -> web.Application:
    """Return a backend that needs a while until it accepts a runner."""
    server = socketio.AsyncServer(async_mode="aiohttp")

    @server.on("connect")
    async def accept(_sid: str, _environ: object, _auth: object = None) -> None:
        await asyncio.sleep(accepts_after)

    app = web.Application()
    server.attach(app)
    return app


async def _connect(sio: BackendClient, url: str) -> None:
    await sio.connect(url, transports=["websocket"], namespaces=["/"])


async def test_a_backend_that_accepts_slowly_is_waited_for() -> None:
    sio = BackendClient()
    async with _served(_backend(accepts_after=1.2)) as url:
        await _connect(sio, url)
        assert sio.connected
        await sio.disconnect()


async def _silent(request: web.Request) -> web.WebSocketResponse:
    await asyncio.Event().wait()
    raise AssertionError(request)


async def _upgrades_only(request: web.Request) -> web.WebSocketResponse:
    ws = web.WebSocketResponse()
    await ws.prepare(request)
    await asyncio.Event().wait()
    return ws


async def _hangs_up(request: web.Request) -> web.WebSocketResponse:
    ws = web.WebSocketResponse()
    await ws.prepare(request)
    await ws.close(code=1012)
    return ws


async def _talks_nonsense(request: web.Request) -> web.WebSocketResponse:
    ws = web.WebSocketResponse()
    await ws.prepare(request)
    await ws.send_str("0nonsense")
    return ws


async def _unavailable(_request: web.Request) -> web.Response:
    return web.Response(status=503)


@pytest.mark.parametrize(
    "answer", [_silent, _upgrades_only, _hangs_up, _talks_nonsense, _unavailable]
)
async def test_every_failed_attempt_is_a_connection_error_and_leaves_nothing(
    answer: Callable[[web.Request], Awaitable[web.StreamResponse]],
) -> None:
    sio = BackendClient()
    broken = web.Application()
    broken.router.add_get("/socket.io/", answer)
    async with _served(broken) as url:
        with (
            patch.object(client, "CONNECT_TIMEOUT", 0.3),
            pytest.raises(socketio.exceptions.ConnectionError),
        ):
            await _connect(sio, url)
    assert (sio.eio.http, sio.eio.state) == (None, "disconnected")

    async with _served(_backend()) as url:
        await _connect(sio, url)
        assert sio.connected
        await sio.disconnect()


async def test_a_backend_that_never_accepts_is_given_up() -> None:
    sio = BackendClient()
    async with _served(_backend(accepts_after=60)) as url:
        with (
            patch.object(client, "CONNECT_TIMEOUT", 0.3),
            pytest.raises(socketio.exceptions.ConnectionError),
        ):
            await _connect(sio, url)
    assert (sio.connected, sio.eio.state) == (False, "disconnected")


async def test_the_wait_ends_with_the_connection() -> None:
    sio = BackendClient()
    async with _served(_backend()) as url:
        await _connect(sio, url)
        waiting = asyncio.create_task(sio.wait())
        await asyncio.sleep(0)
        assert not waiting.done()
        await sio.disconnect()
        await eventually(waiting.done)


class _Clock:
    """The time an outage goes by."""

    def __init__(self) -> None:
        self.seconds = 1000.0

    def monotonic(self) -> float:
        return self.seconds


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> _Clock:
    fake = _Clock()
    monkeypatch.setattr(client, "time", fake)
    return fake


@pytest.mark.parametrize(
    ("away", "longest"), [(0, 1), (10, 1), (40, 4), (300, 30), (86_400, 30)]
)
def test_the_pause_is_a_tenth_of_the_outage(
    clock: _Clock, away: float, longest: float
) -> None:
    outage = Outage()
    clock.seconds += away
    pauses = [outage.pause() for _ in range(200)]
    assert longest / 2 <= min(pauses) < max(pauses) <= longest


def test_a_runner_finds_a_restarted_backend_within_seconds(clock: _Clock) -> None:
    """However long the restart takes, the runner is late by a tenth of it."""
    outage = Outage()
    attempts = []
    while clock.seconds < 1060:
        attempts.append(clock.seconds)
        clock.seconds += outage.pause()
    gaps = [after - before for before, after in itertools.pairwise(attempts)]
    assert max(gaps) <= 6
    assert len(attempts) < 100


def test_only_a_connection_that_lasts_ends_the_outage(clock: _Clock) -> None:
    outage = Outage()
    clock.seconds += 200
    outage.connected()
    clock.seconds += 5
    outage.lost()
    assert outage.pause() > 10

    outage.connected()
    clock.seconds += 60
    outage.lost()
    assert outage.pause() <= 1
