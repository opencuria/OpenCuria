"""Requests share connections to a process only when nothing can go wrong."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable
from functools import partial
from unittest.mock import AsyncMock

import httpcore
import pytest

from apps.gateway.http1 import Exchange
from apps.gateway.proxy import ASGIMessage, Upstream, UpstreamError, forward_http
from apps.gateway.services.connections import ConnectionKey, WorkspaceConnections
from tests.apps.gateway.test_proxy import body_of, call_http
from tests.apps.gateway.upstream_fixtures import SocketStream, close_streams

OK = b"HTTP/1.1 200 OK\r\nConnection: keep-alive\r\nContent-Length: 2\r\n\r\nok"
KEY = ConnectionKey(user_id=1, pid=10, port=3000)

#: Answers the *n*-th request of the *c*-th connection (both from 0); None
#: closes the connection without an answer.
Answer = Callable[[int, int], bytes | None]


class Server:
    """A process that answers request by request as a test wants."""

    def __init__(self, answer: Answer) -> None:
        self.answer = answer
        #: Requests per connection.
        self.connections: list[list[bytes]] = []
        self.closed = 0
        #: How many connections are served at a time; the others wait.
        self.workers = asyncio.Semaphore(100)

    async def serve(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        async with self.workers:
            await self._serve(reader, writer)

    async def _serve(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        number = len(self.connections)
        self.connections.append([])
        try:
            while True:
                head = await reader.readuntil(b"\r\n\r\n")
                length = head.lower().partition(b"content-length: ")[2]
                if length:
                    head += await reader.readexactly(int(length.split(b"\r\n")[0]))
                self.connections[number].append(head)
                answer = self.answer(number, len(self.connections[number]) - 1)
                if answer is None:
                    return
                writer.write(answer)
                await writer.drain()
        except (asyncio.IncompleteReadError, ConnectionError):
            pass
        finally:
            self.closed += 1
            writer.close()


@pytest.fixture
async def start() -> AsyncIterator[
    Callable[[Answer], Awaitable[tuple[Server, Upstream]]]
]:
    running: list[asyncio.Server] = []

    async def start(answer: Answer) -> tuple[Server, Upstream]:
        server = Server(answer)
        running.append(await asyncio.start_server(server.serve, "127.0.0.1", 0))
        port = running[-1].sockets[0].getsockname()[1]
        pool = WorkspaceConnections()

        async def dial() -> SocketStream:
            return SocketStream(*await asyncio.open_connection("127.0.0.1", port))

        return server, Upstream(
            open_stream=partial(pool.connect, KEY, dial, reuse=False),
            reuse_stream=partial(pool.connect, KEY, dial, reuse=True),
            port=port,
            public_host="app.test",
        )

    yield start
    await close_streams()
    for server in running:
        server.close()


def lines(server: Server) -> list[list[bytes]]:
    return [
        [request.split(b" HTTP/1.1")[0] for request in requests]
        for requests in server.connections
    ]


async def test_reads_share_one_connection(start):
    server, upstream = await start(lambda connection, request: OK)
    for path in ("/a", "/b", "/c"):
        assert body_of(await call_http(upstream, path=path)) == b"ok"
    assert lines(server) == [[b"GET /a", b"GET /b", b"GET /c"]]


async def test_servers_with_one_worker_per_connection_answer_everyone(start):
    server, upstream = await start(lambda connection, request: OK)
    server.workers = asyncio.Semaphore(1)
    length = [(b"content-length", b"3")]
    await call_http(upstream, path="/a")
    async with asyncio.timeout(1):  # Not only once unused connections expire.
        await asyncio.gather(
            call_http(upstream, "POST", "/b", headers=length, body=b"abc"),
            *(call_http(upstream, path=f"/{number}") for number in range(5)),
        )
    assert sum(len(requests) for requests in server.connections) == 7


async def test_requests_that_may_change_something_get_their_own_connection(start):
    server, upstream = await start(lambda connection, request: OK)
    await call_http(upstream, path="/a")
    length = [(b"content-length", b"3")]
    await call_http(upstream, "POST", "/b", headers=length, body=b"abc")
    await call_http(upstream, "DELETE", "/c")
    # A read with a body: servers disagree about where such a request ends.
    await call_http(upstream, "GET", "/d", headers=length, body=b"abc")
    await call_http(upstream, path="/e")
    assert lines(server) == [
        [b"GET /a", b"GET /e"],
        [b"POST /b"],
        [b"DELETE /c"],
        [b"GET /d"],
    ]


async def test_a_read_on_a_connection_closed_meanwhile_is_sent_again(start):
    server, upstream = await start(
        lambda connection, request: None if (connection, request) == (0, 1) else OK
    )
    await call_http(upstream, path="/a")
    assert body_of(await call_http(upstream, path="/b")) == b"ok"
    assert lines(server) == [[b"GET /a", b"GET /b"], [b"GET /b"]]


@pytest.mark.parametrize("method", ["GET", "POST"])
async def test_a_new_connection_that_breaks_is_not_tried_again(start, method):
    server, upstream = await start(lambda connection, request: None)
    with pytest.raises(UpstreamError, match="without sending a response"):
        await call_http(upstream, method, "/a")
    assert len(server.connections) == 1


@pytest.mark.parametrize(
    "answer",
    [
        OK + b"HTTP/1.1 200 OK\r\nContent-Length: 4\r\n\r\nevil",
        b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\nok",
        b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\nConnection: close\r\n\r\nok",
        b"HTTP/1.0 200 OK\r\nConnection: keep-alive\r\nContent-Length: 2\r\n\r\nok",
    ],
    ids=["bytes beyond the answer", "nothing said", "connection: close", "http/1.0"],
)
async def test_connections_without_a_clean_end_or_an_offer_are_not_reused(
    start, answer
):
    server, upstream = await start(
        lambda connection, request: answer if connection == 0 else OK
    )
    assert body_of(await call_http(upstream, path="/a")) == b"ok"
    assert body_of(await call_http(upstream, path="/b")) == b"ok"
    assert lines(server) == [[b"GET /a"], [b"GET /b"]]


async def test_a_head_answer_with_a_body_does_not_leak_into_the_next(start):
    server, upstream = await start(lambda connection, request: OK)
    assert body_of(await call_http(upstream, "HEAD", "/a")) == b""
    sent = await call_http(upstream, path="/b")
    assert (sent[0]["status"], body_of(sent)) == (200, b"ok")
    assert lines(server) == [[b"HEAD /a"], [b"GET /b"]]


async def test_an_answer_that_breaks_off_is_not_requested_again(start):
    half = b"HTTP/1.1 200 OK\r\nContent-Length: 100\r\n\r\nhalf"
    server, upstream = await start(
        lambda connection, request: [OK, half, None][request]
    )
    await call_http(upstream, path="/a")

    sent: list[ASGIMessage] = []

    async def send(message: ASGIMessage) -> None:
        sent.append(message)
        if message.get("body") == b"half":
            inbox.put_nowait({"type": "http.disconnect"})

    inbox: asyncio.Queue[ASGIMessage] = asyncio.Queue()
    inbox.put_nowait({"type": "http.request", "body": b"", "more_body": False})
    scope: ASGIMessage = {"type": "http", "method": "GET", "headers": []}
    await asyncio.wait_for(
        forward_http(scope, inbox.get, send, upstream, "/b"), timeout=5
    )

    # The client left in the middle: the connection closed with it.
    assert [message.get("body") for message in sent] == [None, b"half"]
    await call_http(upstream, path="/c")
    assert lines(server) == [[b"GET /a", b"GET /b"], [b"GET /c"]]


async def test_an_exchange_cancelled_at_its_end_still_closes(start, monkeypatch):
    server, upstream = await start(lambda connection, request: OK)
    exchange = Exchange(
        httpcore.Request("GET", "http://localhost/a", headers={"host": "app"}),
        upstream.open_stream,
        upstream.reuse_stream,
    )
    response = await exchange.head()
    cancelled = AsyncMock(side_effect=asyncio.CancelledError)
    monkeypatch.setattr(response, "aclose", cancelled)
    with pytest.raises(asyncio.CancelledError):
        await exchange.aclose()
    await asyncio.sleep(0.05)
    assert server.closed == 1
