"""Forwarding HTTP requests to a workspace process (headers, streaming, errors).

A real local aiohttp server plays the workspace process; a socket-backed
byte stream stands in for the runner's workspace TCP stream.
"""

from __future__ import annotations

import asyncio
import json

import httpcore
import pytest

from apps.gateway import proxy
from apps.gateway.proxy import (
    ASGIMessage,
    GatewayError,
    Headers,
    ResponseRefusedError,
    Upstream,
    UpstreamError,
    fetch_head,
    forward_http,
    rewrite_location,
    send_error,
    upstream_headers,
)
from apps.harness.access.base import StreamClosedError, WorkspaceByteStream
from tests.apps.gateway.upstream_fixtures import BASE, upstream_for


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
            (b"x-forwarded-host", b"spoofed.example"),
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
    assert headers["x-forwarded-proto"] == "http"
    # The client's own credentials pass.
    assert headers["authorization"] == "Bearer app-own-token"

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
    assert headers[b"location"] == f"{BASE}/home".encode()
    assert headers[b"set-cookie"] == f"sid=42; HttpOnly; Path={BASE}/".encode()


async def test_an_upstream_at_the_root_keeps_paths_and_host_only_cookies(
    workspace_process,
):
    upstream = upstream_for(
        workspace_process.port, public_host="k3x7.preview.test", base_path=""
    )
    sent = await call_http(upstream, path="/login")
    headers = dict(sent[0]["headers"])
    assert headers[b"location"] == b"/home"
    assert headers[b"set-cookie"] == b"sid=42; HttpOnly; Path=/"


@pytest.mark.parametrize(
    ("location", "expected"),
    [
        ("/next?a=1", f"{BASE}/next?a=1"),
        ("http://localhost:3000/x#top", f"{BASE}/x#top"),
        ("//127.0.0.1:3000/x", f"{BASE}/x"),
        # Other hosts and ports only map where the ingress locates them.
        ("http://localhost:9000/x", "/located/localhost/9000/x"),
        ("https://example.com/x", "https://example.com/x"),
        ("mailto:x@example.com", "mailto:x@example.com"),
        ("http://[bad/x", "http://[bad/x"),
    ],
)
def test_redirects_map_the_process_and_what_the_ingress_locates(location, expected):
    def locate(host: str, port: int) -> str | None:
        return f"/located/{host}/{port}" if host == "localhost" else None

    upstream = upstream_for(3000, locate=locate)
    assert rewrite_location(location, upstream) == expected


async def test_ingress_filters_adjust_headers_and_rewrite_bodies(workspace_process):
    seen: list[int] = []

    def requests(headers: Headers) -> Headers:
        return [*headers, (b"x-filtered", b"yes")]

    async def upper(chunks):
        async for chunk in chunks:
            yield chunk.upper()

    def responses(status: int, headers: Headers):
        seen.append(status)
        kept = [(k, v) for k, v in headers if k != b"content-length"]
        return [*kept, (b"x-policy", b"on")], upper

    upstream = upstream_for(
        workspace_process.port, request_filter=requests, response_filter=responses
    )
    sent = await call_http(upstream, path="/chunks")

    assert seen == [200]
    assert (b"x-policy", b"on") in sent[0]["headers"]
    assert body_of(sent) == b"ONE,TWO,THREE"
    sent = await call_http(upstream, path="/echo")
    request = workspace_process.requests[-1]
    assert {k.lower(): v for k, v in request["headers"].items()}["x-filtered"] == "yes"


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

    upstream = Upstream(open_stream=refused, port=3000, public_host="api.test")
    with pytest.raises(UpstreamError, match="Connection refused"):
        await call_http(upstream, path="/")


def test_upstream_headers_frame_chunked_bodies():
    upstream = upstream_for(3000, public_host="api.opencuria.local:8080")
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

    sent.clear()
    await send_error(
        {"type": "http"},
        send,
        GatewayError(404, "Gone", "gone"),
        extra_headers=[(b"x-robots-tag", b"noindex")],
        document=b"<p>Gone</p>",
    )
    assert (b"content-type", b"text/html; charset=utf-8") in sent[0]["headers"]
    assert (b"x-robots-tag", b"noindex") in sent[0]["headers"]
    assert sent[1]["body"] == b"<p>Gone</p>"


async def test_workspace_backend_refuses_local_sockets():
    """Workspace connections are TCP streams; a local socket is refused."""

    async def no_stream() -> WorkspaceByteStream:
        raise AssertionError("a local socket never opens a workspace stream")

    backend = proxy._WorkspaceBackend(no_stream)
    with pytest.raises(httpcore.ConnectError, match="Local sockets"):
        await backend.connect_unix_socket("/run/docker.sock")


async def test_cookies_keep_their_path_when_the_ingress_says_so(workspace_process):
    upstream = upstream_for(workspace_process.port, cookie_path="")
    sent = await call_http(upstream, path="/login")
    headers = dict(sent[0]["headers"])
    # Redirects still go under the base path; the cookie stays host-wide.
    assert headers[b"location"] == f"{BASE}/home".encode()
    assert headers[b"set-cookie"] == b"sid=42; HttpOnly; Path=/"


async def test_a_response_filter_can_withhold_the_answer(workspace_process):
    def refuse(status, headers):
        raise ResponseRefusedError(GatewayError(403, "No.", "blocked"))

    upstream = upstream_for(workspace_process.port, response_filter=refuse)
    with pytest.raises(ResponseRefusedError) as refused:
        await call_http(upstream, path="/echo")
    assert refused.value.error.code == "blocked"
    # The process got the request (as browsers send simple requests).
    assert workspace_process.requests[-1]["path_qs"] == "/echo"


async def test_head_requests_return_status_and_headers_only(workspace_process):
    def never(headers):
        raise AssertionError("fetch_head sends its headers as they are")

    upstream = upstream_for(workspace_process.port, request_filter=never)
    status, headers = await fetch_head(
        upstream, "OPTIONS", "/echo?x=1", [(b"origin", b"http://localhost:5173")]
    )
    assert status == 200
    assert (b"x-upstream", b"yes") in headers
    seen = workspace_process.requests[-1]
    assert (seen["method"], seen["path_qs"]) == ("OPTIONS", "/echo?x=1")
    assert seen["headers"]["Origin"] == "http://localhost:5173"
    assert seen["headers"]["Host"] == f"localhost:{workspace_process.port}"


async def test_head_requests_to_a_closed_port_fail():
    async def refuse() -> WorkspaceByteStream:
        raise OSError("connection refused")

    upstream = Upstream(open_stream=refuse, port=1, public_host="h")
    with pytest.raises(UpstreamError):
        await fetch_head(upstream, "OPTIONS", "/", [])
