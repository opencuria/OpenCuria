"""Forwarding app requests to a workspace process (HTTP, streaming, WebSocket).

A real local aiohttp server plays the workspace process; a socket-backed
byte stream stands in for the runner's workspace TCP stream.
"""

from __future__ import annotations

import asyncio
import json

import httpcore
import pytest

from apps.harness.access.base import StreamClosedError, WorkspaceByteStream
from apps.mobile_apps.gateway_protocol import BackendAddress
from apps.mobile_apps.realtime import proxy
from apps.mobile_apps.realtime.proxy import (
    ASGIMessage,
    GatewayError,
    Upstream,
    UpstreamError,
    forward_http,
    send_error,
    upstream_headers,
)
from tests.apps.mobile_apps.realtime.upstream_fixtures import APP, upstream_for


async def call_http(
    upstream, method="GET", path="/", *, query=b"", headers=(), body=b""
):
    inbox: asyncio.Queue[ASGIMessage] = asyncio.Queue()
    inbox.put_nowait({"type": "http.request", "body": body, "more_body": False})
    sent: list[ASGIMessage] = []

    async def send(message: ASGIMessage) -> None:
        sent.append(message)

    scope: ASGIMessage = {
        "type": "http",
        "method": method,
        "headers": list(headers),
        "query_string": query,
    }
    await forward_http(scope, inbox.get, send, upstream, path)
    return sent


def body_of(sent: list[ASGIMessage]) -> bytes:
    return b"".join(
        m.get("body", b"") for m in sent if m["type"] == "http.response.body"
    )


async def test_request_reaches_the_process_as_a_local_call(workspace_process):
    sent = await call_http(
        upstream_for(workspace_process.port),
        "POST",
        "/echo",
        query=b"page=2",
        headers=[
            (b"host", b"10.0.2.2:8000"),
            (b"x-opencuria-app-session", b"secret-token"),
            (b"authorization", b"Bearer app-own-token"),
            (b"content-type", b"application/json"),
            (b"content-length", b"11"),
            (b"connection", b"keep-alive"),
        ],
        body=b'{"todo": 1}',
    )

    request = workspace_process.requests[0]
    assert (request["method"], request["path_qs"]) == ("POST", "/echo?page=2")
    assert request["body"] == b'{"todo": 1}'
    headers = {k.lower(): v for k, v in request["headers"].items()}
    assert headers["host"] == f"localhost:{workspace_process.port}"
    assert headers["x-forwarded-host"] == "api.opencuria.local"
    # The app's own credentials pass, OpenCuria's session never does.
    assert headers["authorization"] == "Bearer app-own-token"
    assert "x-opencuria-app-session" not in headers

    start = sent[0]
    assert start["status"] == 200
    assert (b"x-upstream", b"yes") in start["headers"]
    # Proxies in front of OpenCuria must not buffer (event streams).
    assert (b"x-accel-buffering", b"no") in start["headers"]
    assert json.loads(body_of(sent)) == {"ok": True}


async def test_chunked_response_streams_through(workspace_process):
    sent = await call_http(upstream_for(workspace_process.port), path="/chunks")
    assert sent[0]["status"] == 200
    assert body_of(sent) == b"one,two,three"
    assert sent[-1] == {"type": "http.response.body", "body": b""}


async def test_redirects_and_cookies_stay_on_the_backend(workspace_process):
    sent = await call_http(upstream_for(workspace_process.port), path="/login")
    headers = dict(sent[0]["headers"])
    assert sent[0]["status"] == 302
    assert headers[b"location"] == f"{APP}/api/80/home".encode()
    assert headers[b"set-cookie"] == f"sid=42; HttpOnly; Path={APP}/api/80/".encode()


async def test_app_disconnect_closes_the_event_stream(workspace_process):
    inbox: asyncio.Queue[ASGIMessage] = asyncio.Queue()
    inbox.put_nowait({"type": "http.request", "body": b"", "more_body": False})
    received: list[bytes] = []

    async def send(message: ASGIMessage) -> None:
        if message.get("body"):
            received.append(message["body"])
            if len(received) == 3:
                inbox.put_nowait({"type": "http.disconnect"})

    scope: ASGIMessage = {
        "type": "http",
        "method": "GET",
        "headers": [],
        "query_string": b"",
    }
    await asyncio.wait_for(
        forward_http(
            scope, inbox.get, send, upstream_for(workspace_process.port), "/events"
        ),
        5,
    )
    assert received[:3] == [b"data: 0\n\n", b"data: 1\n\n", b"data: 2\n\n"]
    await asyncio.wait_for(workspace_process.stream_closed.wait(), 5)


async def test_unreachable_process_raises_before_answering():
    async def refused() -> WorkspaceByteStream:
        raise StreamClosedError("connect failed: [Errno 111] Connection refused")

    upstream = Upstream(
        open_stream=refused, port=3000, address=BackendAddress("api", 80), app_path=APP
    )
    with pytest.raises(UpstreamError, match="Connection refused"):
        await call_http(upstream, path="/")


def test_upstream_headers_frame_chunked_bodies():
    upstream = upstream_for(3000, BackendAddress("api", 8080))
    headers, has_body = upstream_headers(
        [(b"transfer-encoding", b"chunked"), (b"x-forwarded-for", b"1.2.3.4")],
        upstream,
    )
    assert has_body
    assert (b"transfer-encoding", b"chunked") in headers
    assert (b"x-forwarded-host", b"api.opencuria.local:8080") in headers
    assert all(name != b"x-forwarded-for" for name, _ in headers)


async def test_errors_are_json_with_retry_hints_and_websocket_denials():
    sent: list[ASGIMessage] = []

    async def send(message: ASGIMessage) -> None:
        sent.append(message)

    await send_error({"type": "http"}, send, GatewayError(503, "Starting", "busy", 5))
    assert sent[0]["status"] == 503
    assert (b"retry-after", b"5") in sent[0]["headers"]
    assert json.loads(sent[1]["body"]) == {"detail": "Starting", "code": "busy"}

    sent.clear()
    await send_error(
        {"type": "websocket", "extensions": {}}, send, GatewayError(503, "x", "busy")
    )
    assert sent == [{"type": "websocket.close", "code": 1013}]


async def test_workspace_backend_refuses_local_sockets():
    """Workspace connections are TCP streams; a local socket is refused."""

    async def no_stream() -> WorkspaceByteStream:
        raise AssertionError("a local socket never opens a workspace stream")

    backend = proxy._WorkspaceBackend(no_stream)
    with pytest.raises(httpcore.ConnectError, match="Local sockets"):
        await backend.connect_unix_socket("/run/docker.sock")
