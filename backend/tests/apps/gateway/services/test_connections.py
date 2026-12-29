"""The HTTP connections of a workspace: limits, order and reuse."""

from __future__ import annotations

import asyncio

import pytest

from apps.gateway.http1 import KeptStream
from apps.gateway.services import connections
from apps.gateway.services.connections import (
    ConnectionKey,
    NoFreeConnectionError,
    WorkspaceConnections,
)
from apps.harness.access.base import WorkspaceByteStream
from tests.apps.gateway.backend_fixtures import IdleStream

ALICE = ConnectionKey(user_id=1, pid=10, port=3000)
BOB = ConnectionKey(user_id=2, pid=10, port=3000)


class Stream(IdleStream):
    """An open workspace stream that records its close."""

    def __init__(self, *, direct: bool = False) -> None:
        super().__init__(direct=direct)
        self.closed = False

    async def aclose(self) -> None:
        self.closed = True


class Workspace:
    """Opens streams and remembers them."""

    def __init__(self, *, direct: bool = False) -> None:
        self.direct = direct
        self.streams: list[Stream] = []

    async def open(self) -> WorkspaceByteStream:
        self.streams.append(Stream(direct=self.direct))
        return self.streams[-1]


@pytest.fixture
def pool(monkeypatch) -> WorkspaceConnections:
    monkeypatch.setattr(connections, "RELAYED_CONNECTIONS", 1)
    monkeypatch.setattr(connections, "DIRECT_CONNECTIONS", 3)
    return WorkspaceConnections()


async def settle() -> None:
    for _ in range(5):
        await asyncio.sleep(0)


async def finish(connection: KeptStream) -> None:
    """End a request whose answer arrived."""
    await connection.receive()
    connection.keep()
    await settle()


async def test_a_kept_connection_serves_the_next_read_of_its_key(pool):
    workspace = Workspace()
    first = await pool.connect(ALICE, workspace.open, reuse=True)
    assert not first.reused
    first.keep()

    again = await pool.connect(ALICE, workspace.open, reuse=True)

    assert again is first
    assert again.reused
    assert len(workspace.streams) == 1


async def test_kept_connections_never_change_hands(pool):
    workspace = Workspace()
    (await pool.connect(ALICE, workspace.open, reuse=True)).keep()

    other = await pool.connect(BOB, workspace.open, reuse=True)

    # The only place went to Bob once Alice's connection was closed.
    assert not other.reused
    assert [stream.closed for stream in workspace.streams] == [True, False]


async def test_requests_with_a_body_get_a_new_connection(pool):
    workspace = Workspace()
    (await pool.connect(ALICE, workspace.open, reuse=True)).keep()
    fresh = await pool.connect(ALICE, workspace.open, reuse=False)
    assert not fresh.reused
    assert [stream.closed for stream in workspace.streams] == [True, False]


async def test_a_connection_the_process_closed_is_not_reused(pool):
    workspace = Workspace()
    (await pool.connect(ALICE, workspace.open, reuse=True)).keep()
    workspace.streams[0].ended = True

    fresh = await pool.connect(ALICE, workspace.open, reuse=True)

    assert not fresh.reused
    assert workspace.streams[0].closed


async def test_unused_connections_close_after_a_moment(pool, monkeypatch):
    monkeypatch.setattr(connections, "KEEP_ALIVE_SECONDS", 0.01)
    workspace = Workspace()
    (await pool.connect(ALICE, workspace.open, reuse=True)).keep()
    await asyncio.sleep(0.05)
    assert workspace.streams[0].closed
    assert not (await pool.connect(ALICE, workspace.open, reuse=True)).reused


async def test_connections_are_not_reused_for_long(pool, monkeypatch):
    monkeypatch.setattr(connections, "REUSE_SECONDS", 0.0)
    workspace = Workspace()
    await finish(await pool.connect(ALICE, workspace.open, reuse=True))
    assert workspace.streams[0].closed


@pytest.mark.parametrize("reused", [False, True])
async def test_an_overdue_answer_frees_workers(pool, monkeypatch, reused):
    monkeypatch.setattr(connections, "ANSWER_SECONDS", 0.01)
    workspace = Workspace(direct=True)
    unused = await pool.connect(ALICE, workspace.open, reuse=True)
    elsewhere = await pool.connect(BOB, workspace.open, reuse=True)
    if reused:
        await finish(elsewhere)
        elsewhere = await pool.connect(BOB, workspace.open, reuse=True)
        assert elsewhere.reused
    await finish(unused)

    await asyncio.sleep(0.05)
    # Bob's server may need the worker Alice's connection holds.
    assert [stream.closed for stream in workspace.streams] == [True, False]
    await finish(await pool.connect(ALICE, workspace.open, reuse=True))
    assert workspace.streams[2].closed

    await elsewhere.receive()
    await finish(await pool.connect(ALICE, workspace.open, reuse=True))
    assert not workspace.streams[3].closed


async def test_overdue_answers_come_before_requests_in_the_queue(pool, monkeypatch):
    monkeypatch.setattr(connections, "ANSWER_SECONDS", 0.01)
    monkeypatch.setattr(connections, "DIRECT_CONNECTIONS", 2)
    workspace = Workspace(direct=True)
    busy = await pool.connect(ALICE, workspace.open, reuse=True)
    await pool.connect(ALICE, workspace.open, reuse=False)
    queued = asyncio.create_task(pool.connect(ALICE, workspace.open, reuse=True))
    await asyncio.sleep(0.05)
    assert not queued.done()

    await finish(busy)

    assert workspace.streams[0].closed
    assert not (await queued).reused


@pytest.mark.parametrize("ended", [False, True])
async def test_unused_connections_stay_once_new_ones_are_answered(
    pool, monkeypatch, ended
):
    monkeypatch.setattr(connections, "ANSWER_SECONDS", 0.01)
    workspace = Workspace(direct=True)
    await finish(await pool.connect(ALICE, workspace.open, reuse=True))
    other = await pool.connect(BOB, workspace.open, reuse=False)
    await (other.aclose() if ended else other.receive())
    await asyncio.sleep(0.05)
    assert not workspace.streams[0].closed


async def test_connections_of_other_kinds_free_workers_too(pool, monkeypatch):
    monkeypatch.setattr(connections, "ANSWER_SECONDS", 0.01)
    workspace = Workspace()
    await finish(await pool.connect(ALICE, workspace.open, reuse=True))
    ended: list[bool] = []
    websocket = pool.watch(Stream(), lambda: ended.append(True))
    await asyncio.sleep(0.05)
    assert workspace.streams[0].closed
    await websocket.aclose()
    await websocket.aclose()
    assert ended == [True]


async def test_waiting_requests_go_in_order(pool):
    workspace = Workspace()
    busy = await pool.connect(ALICE, workspace.open, reuse=True)
    order: list[str] = []

    async def request(name: str, key: ConnectionKey) -> None:
        stream = await pool.connect(key, workspace.open, reuse=True)
        order.append(f"{name}:{stream.reused}")
        stream.keep()

    requests = [
        asyncio.create_task(request("alice", ALICE)),
        asyncio.create_task(request("bob", BOB)),
        asyncio.create_task(request("alice again", ALICE)),
    ]
    await settle()
    assert order == []
    busy.keep()
    await asyncio.gather(*requests)

    assert order == ["alice:True", "bob:False", "alice again:False"]
    assert [stream.closed for stream in workspace.streams] == [True, True, False]


async def test_direct_connections_raise_the_limit_and_relayed_ones_lower_it(pool):
    workspace = Workspace(direct=True)
    opened = await asyncio.gather(
        *(pool.connect(ALICE, workspace.open, reuse=True) for _ in range(3))
    )
    fourth = asyncio.create_task(pool.connect(ALICE, workspace.open, reuse=True))
    await settle()
    assert not fourth.done()

    workspace.direct = False  # E.g. the guest's SSH server refuses them now.
    await opened[0].aclose()
    await fourth
    fifth = asyncio.create_task(pool.connect(ALICE, workspace.open, reuse=True))
    await opened[1].aclose()
    await settle()
    assert not fifth.done()  # Two are open; relayed ones are limited to one.
    fifth.cancel()


async def test_waiting_ends_and_gives_the_place_to_the_next(pool, monkeypatch):
    monkeypatch.setattr(connections, "CONNECTION_WAIT_SECONDS", 0.01)
    workspace = Workspace()
    busy = await pool.connect(ALICE, workspace.open, reuse=True)
    with pytest.raises(NoFreeConnectionError):
        await pool.connect(ALICE, workspace.open, reuse=True)
    await busy.aclose()
    await busy.aclose()  # Its place comes back once.
    second = await pool.connect(ALICE, workspace.open, reuse=True)
    with pytest.raises(NoFreeConnectionError):
        await pool.connect(ALICE, workspace.open, reuse=True)
    await second.aclose()


@pytest.mark.parametrize("handed", ["connection", "place"])
async def test_a_request_cancelled_at_its_turn_passes_it_on(pool, handed):
    workspace = Workspace()
    busy = await pool.connect(ALICE, workspace.open, reuse=True)
    gone = asyncio.create_task(pool.connect(ALICE, workspace.open, reuse=True))
    waiting = asyncio.create_task(pool.connect(ALICE, workspace.open, reuse=True))
    await settle()

    if handed == "connection":
        busy.keep()
    else:
        await busy.aclose()
    gone.cancel()

    stream = await asyncio.wait_for(waiting, 1)
    assert stream.reused is (handed == "connection")
    assert gone.cancelled()


async def test_a_connection_that_cannot_open_frees_its_place(pool):
    async def refuse() -> WorkspaceByteStream:
        raise RuntimeError("connection refused")

    for _ in range(3):
        with pytest.raises(RuntimeError, match="connection refused"):
            await pool.connect(ALICE, refuse, reuse=True)
