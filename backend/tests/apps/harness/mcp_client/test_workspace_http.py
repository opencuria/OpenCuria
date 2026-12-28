"""Tests for the workspace HTTP bridge (no backend sockets).

Proves MCP HTTP traffic flows through ``WorkspaceAccessor.open_tcp``
(in-memory fake byte streams): chunked bodies, SSE streams, session
headers/cookies, same-origin redirect pinning, TLS-via-workspace, and a
full ``streamable_http_client`` + ``ClientSession`` round-trip.
"""

from __future__ import annotations

import json
import ssl
from collections.abc import Callable

import httpx
import pytest
from typing_extensions import override

from apps.harness.access.base import StreamClosedError, WorkspaceByteStream
from apps.harness.mcp_client import http_messages
from apps.harness.mcp_client.workspace_http import (
    WorkspaceNetworkBackend,
    WorkspaceNetworkStream,
    build_workspace_http_client,
)
from tests.apps.harness.mcp_client.mcp_fixtures import FakeByteStream
from tests.apps.harness.support.fakes import FakeAccessor
from tests.support.rendered_logs import SECRET, rendered_logs


class HttpAccessor(FakeAccessor):
    """Accessor double serving scripted HTTP responses."""

    def __init__(self, responder: Callable[[str, int, bool], list[bytes]]) -> None:
        super().__init__()
        self.responder = responder
        self.calls: list[tuple[str, int, bool, str | None]] = []
        self.streams: list[FakeByteStream] = []

    @override
    async def open_tcp(
        self,
        host: str,
        port: int,
        *,
        tls: bool = False,
        server_hostname: str | None = None,
        timeout: float | None = None,
    ) -> WorkspaceByteStream:
        self.calls.append((host, int(port), bool(tls), server_hostname))
        stream = FakeByteStream(self.responder(host, int(port), bool(tls)))
        self.streams.append(stream)
        return stream


def _http_response(
    body: bytes, *, content_type="application/json", chunked=False, extra=""
) -> list[bytes]:
    if chunked:
        head = (
            "HTTP/1.1 200 OK\r\n"
            f"Content-Type: {content_type}\r\n"
            "Transfer-Encoding: chunked\r\n"
            "Connection: close\r\n"
            f"{extra}\r\n"
        ).encode()
        chunks = [head]
        for i in range(0, len(body), 25):
            part = body[i : i + 25]
            chunks.append(f"{len(part):X}\r\n".encode())
            chunks.append(part)
            chunks.append(b"\r\n")
        chunks.append(b"0\r\n\r\n")
        chunks.append(b"")
        return chunks
    head = (
        "HTTP/1.1 200 OK\r\n"
        f"Content-Type: {content_type}\r\n"
        f"Content-Length: {len(body)}\r\n"
        "Connection: close\r\n"
        f"{extra}\r\n"
    ).encode()
    return [head, body, b""]


async def test_http_bridge_splits_large_writes_into_runner_chunks():
    class BoundedStream(FakeByteStream):
        async def send(self, data: bytes) -> None:
            assert 0 < len(data) <= WorkspaceByteStream.MAX_CHUNK_SIZE
            await super().send(data)

    stream = BoundedStream([])
    bridge = WorkspaceNetworkStream(stream)
    payload = b"x" * (WorkspaceByteStream.MAX_CHUNK_SIZE * 2 + 7)
    await bridge.write(payload)
    assert stream.sent == payload


async def test_http_post_over_workspace_tcp_with_chunked_body():
    body = b'{"jsonrpc":"2.0","id":1,"result":{"ok":true}}'

    def responder(host, port, tls):
        assert (host, port, tls) == ("localhost", 8123, False)
        return _http_response(body, chunked=True)

    accessor = HttpAccessor(responder)
    client, _transport = build_workspace_http_client(
        accessor, "http://localhost:8123/mcp"
    )
    async with client:
        response = await client.post(
            "http://localhost:8123/mcp",
            content=b'{"jsonrpc":"2.0","id":1}',
            headers={"Content-Type": "application/json"},
        )
        assert response.status_code == 200
        assert response.json()["result"] == {"ok": True}
    assert accessor.calls == [("localhost", 8123, False, None)]
    # Request bytes actually went through the fake stream.
    assert b"POST /mcp HTTP/1.1" in bytes(accessor.streams[0].sent)
    assert b"Host: localhost:8123" in bytes(accessor.streams[0].sent)


async def test_a_server_in_the_workspace_cannot_send_endless_messages(monkeypatch):
    """The workspace is the guest's; its answers must fit into the shared worker."""
    monkeypatch.setattr(http_messages, "MAX_MESSAGE_BYTES", 100)
    accessor = HttpAccessor(lambda *_target: _http_response(b"[" * 101, chunked=True))
    client, _transport = build_workspace_http_client(
        accessor, "http://localhost:8123/mcp"
    )
    async with client:
        with pytest.raises(httpx.ReadError, match="message is too large"):
            await client.get("http://localhost:8123/mcp")


async def test_http_sse_stream_over_workspace_tcp():
    sse_body = (
        b'event: message\ndata: {"jsonrpc":"2.0","id":2,"result":{"x":1}}\n\n'
        b'event: message\ndata: {"jsonrpc":"2.0","id":3,"result":{"x":2}}\n\n'
    )

    def responder(host, port, tls):
        return _http_response(sse_body, content_type="text/event-stream", chunked=True)

    accessor = HttpAccessor(responder)
    client, _transport = build_workspace_http_client(
        accessor, "http://localhost:9000/sse"
    )
    async with (
        client,
        client.stream("GET", "http://localhost:9000/sse") as response,
    ):
        assert response.status_code == 200
        text = await response.aread()
        assert '"x":1' in text.decode().replace(" ", "")
    assert accessor.calls[0][:2] == ("localhost", 9000)


async def test_http_cross_origin_redirect_fails_closed():
    target = b'{"ok":true}'

    def responder(host, port, tls):
        if host == "localhost":
            head = (
                b"HTTP/1.1 302 Found\r\nLocation: http://evil:8123/mcp\r\n"
                b"Content-Length: 0\r\nConnection: close\r\n\r\n"
            )
            return [head, b""]
        return _http_response(target)

    accessor = HttpAccessor(responder)
    client, _transport = build_workspace_http_client(
        accessor, "http://localhost:8123/mcp"
    )
    async with client:
        with pytest.raises(httpx.ConnectError, match="escapes pinned origin"):
            await client.post("http://localhost:8123/mcp", content=b"{}")
    # Only the pinned origin was ever dialed through the workspace.
    assert all(call[0] == "localhost" for call in accessor.calls)


async def test_http_tls_goes_through_workspace_relay_with_sni():
    body = b'{"jsonrpc":"2.0","id":1,"result":{}}'

    def responder(host, port, tls):
        return _http_response(body)

    accessor = HttpAccessor(responder)
    client, _transport = build_workspace_http_client(
        accessor, "https://example.internal:443/mcp"
    )
    async with client:
        response = await client.post("https://example.internal:443/mcp", content=b"{}")
        assert response.status_code == 200
    # Plain relay first, then TLS upgrade via start_tls (both workspace-side).
    assert accessor.calls[0][:2] == ("example.internal", 443)
    assert accessor.calls[-1] == ("example.internal", 443, True, "example.internal")


async def test_http_session_headers_and_cookies_round_trip():
    def responder(host, port, tls):
        body = b'{"jsonrpc":"2.0","id":9,"result":{"tools":[]}}'
        return _http_response(
            body, extra="Mcp-Session-Id: sess-123\r\nSet-Cookie: a=b; Path=/\r\n"
        )

    accessor = HttpAccessor(responder)
    client, _transport = build_workspace_http_client(
        accessor,
        "http://localhost:8123/mcp",
        headers={"X-Token": "secret-header"},
    )
    async with client:
        first = await client.post("http://localhost:8123/mcp", content=b"{}")
        assert first.headers.get("mcp-session-id") == "sess-123"
        second = await client.post(
            "http://localhost:8123/mcp",
            content=b"{}",
            headers={"Mcp-Session-Id": "sess-123"},
        )
        assert second.status_code == 200
    sent = bytes(accessor.streams[1].sent)
    assert b"Mcp-Session-Id: sess-123" in sent
    assert b"X-Token: secret-header" in sent
    assert b"Cookie: a=b" in sent


async def test_streamable_http_client_round_trip_over_workspace():
    """Full SDK round-trip (initialize + list_tools) over fake streams."""
    from mcp.client.session import ClientSession
    from mcp.client.streamable_http import streamable_http_client

    call_index = {"n": 0}

    def responder(host, port, tls):
        call_index["n"] += 1
        if call_index["n"] == 1:
            # POST initialize -> JSON response with session header.
            body = json.dumps(
                {
                    "jsonrpc": "2.0",
                    "id": 0,
                    "result": {
                        "protocolVersion": "2024-11-05",
                        "capabilities": {},
                        "serverInfo": {"name": "ws-http", "version": "1"},
                    },
                }
            ).encode()
            return _http_response(
                body,
                content_type="application/json",
                extra="Mcp-Session-Id: sess-1\r\n",
            )
        return _http_response(b"", content_type="application/json")

    accessor = HttpAccessor(responder)
    client, _transport = build_workspace_http_client(
        accessor, "http://localhost:8123/mcp"
    )
    async with (
        client,
        streamable_http_client("http://localhost:8123/mcp", http_client=client) as (
            read,
            write,
            get_session_id,
        ),
        ClientSession(read, write) as session,
    ):
        result = await session.initialize()
        assert result.serverInfo.name == "ws-http"
        assert get_session_id() == "sess-1"
    assert accessor.calls
    assert all(c[0] == "localhost" for c in accessor.calls)


async def test_workspace_network_stream_start_tls_contract():
    raw = FakeByteStream([])
    stream = WorkspaceNetworkStream(raw, already_tls=False)
    # Plain stream: start_tls without relay info is a consistent error.
    with pytest.raises(RuntimeError):
        await stream.start_tls(ssl.create_default_context())
    tls_stream = WorkspaceNetworkStream(raw, already_tls=True)
    with pytest.raises(RuntimeError, match="already terminated"):
        await tls_stream.start_tls(ssl.create_default_context())
    assert stream.get_extra_info("ssl_object") is None
    await stream.aclose()
    assert await stream.read(10) == b""


async def test_workspace_backend_refuses_unix_sockets():
    """MCP HTTP only reaches workspace TCP; unix sockets are refused."""
    backend = WorkspaceNetworkBackend(HttpAccessor(lambda host, port, tls: []))
    with pytest.raises(RuntimeError, match="unix sockets are not supported"):
        await backend.connect_unix_socket("/run/mcp.sock")


class GoneByteStream(FakeByteStream):
    """A relay whose workspace side is gone: closing it fails with a quote."""

    @override
    async def send_eof(self) -> None:
        raise StreamClosedError(f"relay gone after {SECRET}")


async def test_closing_a_gone_relay_is_quiet_and_logs_no_text():
    raw = GoneByteStream([])
    stream = WorkspaceNetworkStream(raw, already_tls=False)

    with rendered_logs() as logs:
        await stream.aclose()

    assert raw.closed
    logs.assert_secret_safe("workspace_relay_close_failed", error="StreamClosedError")
