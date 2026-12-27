"""Events between the Socket.IO servers of several processes, on real Redis."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncGenerator, Callable
from contextlib import asynccontextmanager
from typing import Any

import pytest
import socketio

from common import socketio_events
from common.socketio_events import RedisEventManager
from tests.support.redis_server import RedisServer
from tests.support.socketio_clients import SocketIoClient

CHANNEL = "test-events"


@pytest.fixture(autouse=True)
def _short_pauses(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(socketio_events, "RECONNECT_DELAY", 0.05)


async def stop(manager: Any) -> None:
    """End what a process ends by exiting: the subscription and connections."""
    if (thread := getattr(manager, "thread", None)) is not None:
        thread.cancel()
        await asyncio.wait([thread], timeout=2)
    ours = isinstance(manager, RedisEventManager)
    await (manager._redis if ours else manager.redis).aclose()


class Process(SocketIoClient):
    """The Socket.IO server of one process and a client connected to it."""

    def __init__(self, manager: Any) -> None:
        self.manager = manager
        self.server = socketio.AsyncServer(async_mode="asgi", client_manager=manager)
        super().__init__(self.server)

    async def stop(self) -> None:
        await super().stop()
        await stop(self.manager)


@asynccontextmanager
async def running(redis: Any, *processes: Process) -> AsyncGenerator[None]:
    try:
        for process in processes:
            await process.start()
        await listening(redis, len(processes))
        yield
    finally:
        for process in processes:
            await process.stop()


async def listening(redis: Any, count: int) -> None:
    """Wait until *count* processes listen."""
    for _ in range(500):
        if (await redis.pubsub_numsub(CHANNEL))[0][1] == count:
            return
        await asyncio.sleep(0.01)
    raise TimeoutError(f"{count} processes do not listen")


def manager(url: str, missed: Callable[[], None] = lambda: None) -> RedisEventManager:
    return RedisEventManager(url, channel=CHANNEL, missed=missed)


async def test_an_event_reaches_the_client_of_another_process_once(relay_redis):
    url, redis = relay_redis
    api, worker = Process(manager(url)), Process(manager(url))
    async with running(redis, api, worker):
        for number in range(3):
            await worker.server.emit("news", {"number": number}, to=api.sid)
        heard = [await api.hears() for _ in range(3)]
        assert heard == [["news", {"number": number}] for number in range(3)]
        await worker.server.emit("own", "x", to=worker.sid)
        assert await worker.hears() == ["own", "x"]
        assert await api.hears_nothing()


async def test_the_answer_to_a_call_returns_to_the_process_that_called(relay_redis):
    url, redis = relay_redis
    api, worker = Process(manager(url)), Process(manager(url))
    async with running(redis, api, worker):
        call = asyncio.ensure_future(
            worker.server.call("question", {"a": 1}, to=api.sid, timeout=3)
        )
        text = await api.packet()
        number = text.removeprefix("42").split("[", 1)[0]
        await api.say(f'43{number}["answer"]')
        assert await call == "answer"


@pytest.mark.parametrize("sender", ["ours", "theirs"])
async def test_processes_with_the_library_s_own_manager_understand_us(
    relay_redis, sender
):
    """The lifecycle worker uses it, and the release before this one."""
    url, redis = relay_redis
    ours = Process(manager(url))
    theirs = Process(socketio.AsyncRedisManager(url, channel=CHANNEL))
    source, target = (ours, theirs) if sender == "ours" else (theirs, ours)
    async with running(redis, ours, theirs):
        await source.server.emit("news", {"data": "ü"}, to=target.sid)
        assert await target.hears() == ["news", {"data": "ü"}]


async def test_a_restart_of_redis_is_told_and_overcome(
    redis_server: RedisServer, relay_redis
):
    """What was emitted meanwhile is gone: whoever waits has to know."""
    url, redis = relay_redis
    told = asyncio.Event()
    api, worker = Process(manager(url, told.set)), Process(manager(url))
    async with running(redis, api, worker):
        assert told.is_set()
        told.clear()
        await redis_server.stop()
        # Emitting neither fails nor waits, and clients here still get events.
        async with asyncio.timeout(1):
            await worker.server.emit("lost", 1, to=api.sid)
            await api.server.emit("here", 2, to=api.sid)
        assert await api.hears() == ["here", 2]
        await asyncio.sleep(0.2)
        assert not told.is_set()

        await redis_server.start()
        await asyncio.wait_for(told.wait(), 3)
        await listening(redis, 2)
        await worker.server.emit("again", 3, to=api.sid)
        assert await api.hears() == ["again", 3]


async def test_a_broken_subscription_is_told(relay_redis):
    url, redis = relay_redis
    told = asyncio.Event()
    api = Process(manager(url, told.set))
    async with running(redis, api):
        told.clear()
        await redis.execute_command("CLIENT", "KILL", "TYPE", "pubsub")
        await asyncio.wait_for(told.wait(), 3)


async def test_redis_that_does_not_answer_holds_up_no_emitter(monkeypatch):
    """For example a stopped virtual machine: the connection stays open."""
    monkeypatch.setattr(socketio_events, "PUBLISH_TIMEOUT", 0.1)

    async def silence(
        reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        await reader.read()
        writer.close()

    redis = await asyncio.start_server(silence, "127.0.0.1", 0)
    async with redis:
        port = redis.sockets[0].getsockname()[1]
        silent = manager(f"redis://127.0.0.1:{port}/0")
        server = socketio.AsyncServer(async_mode="asgi", client_manager=silent)
        async with asyncio.timeout(1):
            await server.emit("news", 1, to="somebody")
        await stop(silent)


async def test_messages_off_the_protocol_end_nothing(relay_redis):
    url, redis = relay_redis
    api = Process(manager(url))
    async with running(redis, api):
        for message in ("not json", "[]", "{}", '{"method": "emit"}'):
            await redis.publish(CHANNEL, message)
        event = {"method": "emit", "event": "news", "data": [1], "namespace": "/"}
        await redis.publish(CHANNEL, json.dumps({**event, "room": api.sid}))
        assert await api.hears() == ["news", 1]
