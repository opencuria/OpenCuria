"""Forwarding app WebSockets to a workspace process.

A real local aiohttp server plays the workspace process; a socket-backed
byte stream stands in for the runner's workspace TCP stream.
"""

from __future__ import annotations

import asyncio

import pytest
from wsproto import ConnectionType, WSConnection
from wsproto.events import (
    AcceptConnection,
    CloseConnection,
    Ping,
    Pong,
    Request,
    TextMessage,
)

from apps.harness.access.base import WorkspaceByteStream
from apps.mobile_apps.realtime.proxy import MAX_CHUNK, ASGIMessage, UpstreamError
from apps.mobile_apps.realtime.websocket_proxy import _UpstreamSocket, forward_websocket
from tests.apps.mobile_apps.realtime.upstream_fixtures import upstream_for


async def test_websocket_messages_flow_both_ways(workspace_process):
    inbox: asyncio.Queue[ASGIMessage] = asyncio.Queue()
    inbox.put_nowait({"type": "websocket.receive", "text": "hi"})
    inbox.put_nowait({"type": "websocket.receive", "bytes": b"abc"})
    sent: list[ASGIMessage] = []

    async def send(message: ASGIMessage) -> None:
        sent.append(message)
        if sum(m["type"] == "websocket.send" for m in sent) == 2:
            inbox.put_nowait({"type": "websocket.disconnect", "code": 1000})

    scope: ASGIMessage = {
        "type": "websocket",
        "headers": [(b"origin", b"http://api.opencuria.local")],
        "query_string": b"room=1",
        "subprotocols": ["chat"],
        "extensions": {"websocket.http.response": {}},
    }
    await asyncio.wait_for(
        forward_websocket(
            scope, inbox.get, send, upstream_for(workspace_process.port), "/socket"
        ),
        5,
    )
    assert sent[0]["type"] == "websocket.accept"
    assert sent[0]["subprotocol"] == "chat"
    assert {"type": "websocket.send", "text": "echo:hi"} in sent
    assert {"type": "websocket.send", "bytes": b"cba"} in sent


def _ws_scope() -> ASGIMessage:
    return {
        "type": "websocket",
        "headers": [],
        "query_string": b"",
        "subprotocols": [],
        "extensions": {"websocket.http.response": {}},
    }


@pytest.mark.parametrize("answer", [b"", b"SSH-2.0-OpenSSH_9.6\r\n"])
async def test_websocket_process_without_a_handshake_is_unreachable(answer):
    async def hang_up(reader, writer):
        await reader.readuntil(b"\r\n\r\n")
        writer.write(answer)
        await writer.drain()
        writer.close()

    server = await asyncio.start_server(hang_up, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    sent: list[ASGIMessage] = []

    async def send(message: ASGIMessage) -> None:
        sent.append(message)

    async with server:
        with pytest.raises(UpstreamError):
            await asyncio.wait_for(
                forward_websocket(
                    _ws_scope(), asyncio.Queue().get, send, upstream_for(port), "/"
                ),
                5,
            )
    assert sent == []  # The gateway answers the app (502), not the proxy.


async def test_websocket_without_a_close_frame_closes_as_going_away():
    async def accept_then_crash(reader, writer):
        process = WSConnection(ConnectionType.SERVER)
        process.receive_data(await reader.readuntil(b"\r\n\r\n"))
        assert any(isinstance(event, Request) for event in process.events())
        writer.write(process.send(AcceptConnection()))
        await writer.drain()
        writer.close()  # The process died: no close frame.

    server = await asyncio.start_server(accept_then_crash, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    sent: list[ASGIMessage] = []

    async def send(message: ASGIMessage) -> None:
        sent.append(message)

    async with server:
        await asyncio.wait_for(
            forward_websocket(
                _ws_scope(), asyncio.Queue().get, send, upstream_for(port), "/"
            ),
            5,
        )
    assert sent[0]["type"] == "websocket.accept"
    # Apps reconnect on 1001; a normal 1000 would hide the crash.
    assert sent[-1] == {"type": "websocket.close", "code": 1001}


async def test_websocket_frames_never_interleave():
    class SlowStream(WorkspaceByteStream):
        """Every chunk waits for its acknowledgement, like a runner stream."""

        def __init__(self) -> None:
            super().__init__("ws-1", "c-1")
            self.data = bytearray()

        async def receive(self) -> bytes:
            return b""

        async def send(self, data: bytes) -> None:
            self.data += data
            await asyncio.sleep(0)

        async def send_eof(self) -> None:
            return None

        async def aclose(self) -> None:
            return None

        async def wait_closed(self) -> int | None:
            return None

    stream = SlowStream()
    socket = _UpstreamSocket(stream)
    process = WSConnection(ConnectionType.SERVER)
    await socket.send(Request(host="localhost", target="/"))
    process.receive_data(bytes(stream.data))
    list(process.events())
    socket.ws.receive_data(process.send(AcceptConnection()))
    list(socket.ws.events())
    stream.data.clear()
    big = "x" * (3 * MAX_CHUNK)

    # A large message from the app while the process's ping is answered.
    await asyncio.gather(
        socket.send(TextMessage(data=big)), socket.send(Ping(b"p").response())
    )

    process.receive_data(bytes(stream.data))
    events = list(process.events())
    text = "".join(e.data for e in events if isinstance(e, TextMessage))
    assert text == big
    assert any(isinstance(e, Pong) for e in events)
    assert not any(isinstance(e, CloseConnection) for e in events)


async def test_websocket_refused_by_the_process_gets_its_status(workspace_process):
    sent: list[ASGIMessage] = []

    async def send(message: ASGIMessage) -> None:
        sent.append(message)

    scope: ASGIMessage = {
        "type": "websocket",
        "headers": [],
        "query_string": b"",
        "subprotocols": [],
        "extensions": {"websocket.http.response": {}},
    }
    await asyncio.wait_for(
        forward_websocket(
            scope,
            asyncio.Queue().get,
            send,
            upstream_for(workspace_process.port),
            "/echo",
        ),
        5,
    )
    assert sent[0]["type"] == "websocket.http.response.start"
    assert sent[0]["status"] != 101
