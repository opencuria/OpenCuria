"""The end of the API process: announced once, and streams that end with it."""

from __future__ import annotations

import asyncio
import os
import signal
from collections.abc import Iterator
from types import FrameType
from typing import Any

import pytest
from structlog.testing import capture_logs

from common import server_end as module
from common.server_end import EndingEventStreams, ServerEnd, announce_end
from tests.apps.harness.support.helpers import poll_until

SSE = [(b"Content-Type", b"text/event-stream; charset=utf-8")]
DOWNLOAD = [(b"content-type", b"application/zip")]


@pytest.fixture(autouse=True)
def server_end(monkeypatch: pytest.MonkeyPatch) -> ServerEnd:
    """Give each test a process of its own that serves."""
    fresh = ServerEnd()
    monkeypatch.setattr(module, "server_end", fresh)
    return fresh


class Uvicorn:
    """Its signal handler; notes how often it was told to stop."""

    def __init__(self) -> None:
        self.stops: list[int] = []

    def handle_exit(self, signum: int, _frame: FrameType | None) -> None:
        self.stops.append(signum)


@pytest.fixture
def uvicorn() -> Iterator[Uvicorn]:
    server = Uvicorn()
    before = signal.signal(signal.SIGTERM, server.handle_exit)
    yield server
    signal.signal(signal.SIGTERM, before)


def terminate() -> None:
    os.kill(os.getpid(), signal.SIGTERM)


# --- The signal -----------------------------------------------------------------------


async def test_the_clients_hear_of_the_end_before_the_server_stops(
    uvicorn: Uvicorn, server_end: ServerEnd
) -> None:
    order: list[str] = []

    async def announce() -> None:
        order.append(f"began {server_end.has_begun}")
        await asyncio.sleep(0.05)
        order.append(f"stops {uvicorn.stops}")

    give_back = announce_end(announce)
    terminate()
    await poll_until(lambda: uvicorn.stops)
    give_back()

    assert order == ["began True", "stops []"]
    assert uvicorn.stops == [signal.SIGTERM]


async def test_a_notice_that_fails_or_hangs_does_not_stop_the_end(
    uvicorn: Uvicorn, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(module, "ANNOUNCE_SECONDS", 0.05)

    async def hang() -> None:
        await asyncio.Event().wait()

    async def fail() -> None:
        raise RuntimeError("no transport")

    for count, announce in enumerate((hang, fail), start=1):
        monkeypatch.setattr(module, "server_end", ServerEnd())
        give_back = announce_end(announce)
        with capture_logs() as entries:
            terminate()
            await poll_until(lambda count=count: len(uvicorn.stops) == count)
        give_back()
        assert [entry["event"] for entry in entries] == [
            "server_ending",
            "server_end_not_announced",
        ]


async def test_a_second_signal_does_not_wait_for_the_notice(uvicorn: Uvicorn) -> None:
    told = asyncio.Event()

    async def announce() -> None:
        told.set()
        await asyncio.Event().wait()

    give_back = announce_end(announce)
    terminate()
    await told.wait()
    assert uvicorn.stops == []

    terminate()
    await poll_until(lambda: uvicorn.stops)
    give_back()


async def test_given_back_the_signal_is_the_servers_again(uvicorn: Uvicorn) -> None:
    async def announce() -> None:
        raise AssertionError("no longer asked")

    announce_end(announce)()

    assert signal.getsignal(signal.SIGTERM) == uvicorn.handle_exit


async def test_without_a_server_the_signal_stays_as_it_is() -> None:
    before = signal.getsignal(signal.SIGTERM)

    async def announce() -> None:
        raise AssertionError("nobody handles the signal")

    give_back = announce_end(announce)
    assert signal.getsignal(signal.SIGTERM) == before
    give_back()
    assert signal.getsignal(signal.SIGTERM) == before


# --- Event streams --------------------------------------------------------------------


class Client:
    """One request to an app, as Uvicorn passes it on."""

    def __init__(self, *chunks: bytes) -> None:
        self._request: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
        for index, chunk in enumerate(chunks or (b"",), start=1):
            more = index < len(chunks)
            self._request.put_nowait(
                {"type": "http.request", "body": chunk, "more_body": more}
            )
        self.answer: list[dict[str, Any]] = []

    async def receive(self) -> dict[str, Any]:
        return await self._request.get()

    async def send(self, message: dict[str, Any]) -> None:
        self.answer.append(message)

    def leave(self) -> None:
        self._request.put_nowait({"type": "http.disconnect"})

    @property
    def body(self) -> bytes:
        return b"".join(message.get("body", b"") for message in self.answer[1:])

    @property
    def is_complete(self) -> bool:
        return bool(self.answer) and self.answer[-1].get("more_body", False) is False


class Streaming:
    """An app that streams until its client leaves, or until *length* chunks."""

    def __init__(
        self, headers: list[tuple[bytes, bytes]], length: int | None = None
    ) -> None:
        self.headers = headers
        self.length = length
        self.request = b""
        self.left = False

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        more = True
        while more:
            message = await receive()
            self.request += message["body"]
            more = message["more_body"]
        leaving = asyncio.create_task(receive())
        await send(
            {"type": "http.response.start", "status": 200, "headers": self.headers}
        )
        sent = 0
        while not leaving.done() and sent != self.length:
            await send({"type": "http.response.body", "body": b"x", "more_body": True})
            sent += 1
            await asyncio.sleep(0.001)
        if leaving.done():
            self.left = leaving.result() == {"type": "http.disconnect"}
        else:
            leaving.cancel()
            await send({"type": "http.response.body", "body": b""})


def serve(app: Streaming, client: Client) -> asyncio.Task[None]:
    served = EndingEventStreams(app)({"type": "http"}, client.receive, client.send)
    return asyncio.create_task(served)


async def test_an_endless_event_stream_ends_with_the_server(
    server_end: ServerEnd,
) -> None:
    app, client = Streaming(SSE), Client(b"sub", b"scribe")
    serving = serve(app, client)
    await poll_until(lambda: len(client.answer) > 3)
    assert not serving.done()

    server_end.begin()
    async with asyncio.timeout(2):
        await serving

    # The app cleaned up as for a client that left, and the answer is whole.
    assert (app.request, app.left) == (b"subscribe", True)
    assert client.is_complete


async def test_an_event_stream_that_starts_during_the_end_does_not_stay(
    server_end: ServerEnd,
) -> None:
    server_end.begin()
    app, client = Streaming(SSE), Client()

    async with asyncio.timeout(2):
        await serve(app, client)

    assert app.left
    assert client.is_complete


async def test_a_download_gets_the_time_to_finish(server_end: ServerEnd) -> None:
    app, client = Streaming(DOWNLOAD, length=20), Client()
    serving = serve(app, client)
    await poll_until(lambda: len(client.answer) > 3)

    server_end.begin()
    await serving

    assert not app.left
    assert client.body == b"x" * 20
    assert [message for message in client.answer if not message.get("more_body")] == [
        client.answer[0],
        client.answer[-1],
    ]


@pytest.mark.parametrize("headers", [SSE, DOWNLOAD])
async def test_a_client_that_leaves_ends_its_stream(
    headers: list[tuple[bytes, bytes]],
) -> None:
    app, client = Streaming(headers), Client()
    serving = serve(app, client)
    await poll_until(lambda: client.answer)

    client.leave()
    await serving

    assert app.left
    assert not client.is_complete


async def test_a_stream_that_is_over_is_not_ended_again(server_end: ServerEnd) -> None:
    client = Client()
    await serve(Streaming(SSE, length=2), client)
    answer = list(client.answer)

    server_end.begin()
    await asyncio.sleep(0)

    assert client.answer == answer


async def test_an_app_that_fails_leaves_nobody_watching(server_end: ServerEnd) -> None:
    async def broken(_scope: Any, _receive: Any, _send: Any) -> None:
        raise ValueError("broken")

    client = Client()
    with pytest.raises(ValueError, match="broken"):
        await EndingEventStreams(broken)({"type": "http"}, client.receive, client.send)

    server_end.begin()
    assert client.answer == []


async def test_websockets_pass_untouched() -> None:
    """Uvicorn closes them itself."""
    client, seen = Client(), []

    async def app(scope: Any, receive: Any, send: Any) -> None:
        seen.extend([scope, receive, send])

    scope = {"type": "websocket"}
    await EndingEventStreams(app)(scope, client.receive, client.send)

    assert seen == [scope, client.receive, client.send]
