"""Tests for the ASGI routing of the backend process."""

from __future__ import annotations

import asyncio
import json
import uuid
from collections.abc import AsyncGenerator, Awaitable, Callable
from contextlib import asynccontextmanager
from typing import Any
from unittest.mock import AsyncMock

import pytest
from asgiref.typing import (
    ASGIReceiveEvent,
    ASGISendEvent,
    HTTPScope,
    LifespanScope,
)
from django.core import signing
from django.db import InterfaceError, OperationalError

from apps.accounts.services.sessions import session_ref
from apps.mobile_apps.gateway_protocol import SESSION_HEADER
from apps.mobile_apps.services.backends import SESSION_SALT
from apps.runners.services import reply_routing
from apps.workspace_files.realtime.file_links import PREFIX as FILES_PREFIX
from apps.workspace_files.services import tokens
from common.server_end import ServerEnd
from common.tickets import DESKTOP_TICKETS, EntryGrant
from config import routing
from tests.support.database_outage import take_database_away

Recorded = list[tuple[str, str]]


@pytest.fixture
def server_end(monkeypatch: pytest.MonkeyPatch) -> ServerEnd:
    """Give the test a process of its own that serves."""
    fresh = ServerEnd()
    monkeypatch.setattr(routing, "server_end", fresh)
    return fresh


def _recorder(name: str, calls: Recorded) -> Callable[..., Awaitable[None]]:
    async def app(scope: dict[str, Any], receive: Any, send: Any) -> None:
        del receive, send
        calls.append((name, scope["path"]))

    return app


@pytest.fixture
def calls(monkeypatch: pytest.MonkeyPatch) -> Recorded:
    """Replace every mounted app with a recorder; the prefixes stay real."""
    recorded: Recorded = []
    names = ("desktop", "gateway", "files", "socketio")
    monkeypatch.setattr(
        routing,
        "ROUTES",
        tuple(
            (prefixes, _recorder(name, recorded))
            for (prefixes, _), name in zip(routing.ROUTES, names, strict=True)
        ),
    )
    monkeypatch.setattr(routing, "django_asgi", _recorder("django", recorded))
    monkeypatch.setattr(routing, "public_mcp", _recorder("mcp", recorded))
    return recorded


def _http(path: str) -> HTTPScope:
    return {
        "type": "http",
        "asgi": {"version": "3.0", "spec_version": "2.3"},
        "http_version": "1.1",
        "method": "GET",
        "scheme": "http",
        "path": path,
        "raw_path": path.encode(),
        "query_string": b"",
        "root_path": "",
        "headers": [],
        "client": None,
        "server": None,
        "extensions": None,
    }


async def _send(message: ASGISendEvent) -> None:
    del message


async def _receive() -> ASGIReceiveEvent:
    return {"type": "http.disconnect"}


@pytest.mark.parametrize(
    ("path", "app"),
    [
        ("/ws/desktop/ws-1/", "desktop"),
        ("/ws/app-backends/app-1/http/", "gateway"),
        ("/ws/app-backends", "django"),
        ("/socket.io/", "socketio"),
        ("/ws/runner/", "socketio"),
        ("/ws/frontend/", "socketio"),
        ("/api/v1/workspaces/", "django"),
        ("/admin/", "django"),
        ("/ws/desktopx", "django"),
        ("/api/v1/mcp", "mcp"),
        ("/api/v1/mcp/", "mcp"),
        # MCP OAuth (OpenCuria as a client) and the OAuth server are Django's.
        ("/api/v1/mcp-oauth/callback/", "django"),
        ("/api/v1/mcpx", "django"),
        ("/.well-known/oauth-authorization-server", "django"),
    ],
)
async def test_paths_go_to_the_app_of_their_prefix(
    calls: Recorded, path: str, app: str
) -> None:
    """Each prefix reaches its app; everything else is served by Django."""
    await routing.application(_http(path), _receive, _send)

    assert calls == [(app, path)]


async def test_workspace_file_streams_have_their_own_app(calls: Recorded) -> None:
    """Streamed file transfers bypass Django."""
    path = f"{FILES_PREFIX}token/download"
    await routing.application(_http(path), _receive, _send)

    assert calls == [("files", path)]


@pytest.mark.parametrize(
    ("host", "app"),
    [
        ("abcdefghijk23456.preview.oc.test", "preview"),
        ("ABCDEFGHIJK23456.preview.oc.test", "preview"),
        ("oc.test", "django"),
        ("preview.oc.test", "django"),
        ("not-a-key.preview.oc.test", "django"),
    ],
)
async def test_preview_hosts_go_to_the_preview_ingress_before_any_path(
    calls: Recorded,
    monkeypatch: pytest.MonkeyPatch,
    settings: Any,
    host: str,
    app: str,
) -> None:
    """A preview's host is its app's: even /api paths reach the preview."""
    settings.PUBLIC_URL = "https://oc.test"
    settings.PREVIEW_DOMAIN = "preview.oc.test"
    settings.PREVIEW_PORTS = ""
    monkeypatch.setattr(routing, "preview_asgi", _recorder("preview", calls))
    scope = _http("/api/v1/workspaces/")
    scope["headers"] = [(b"host", host.encode())]

    await routing.application(scope, _receive, _send)

    assert calls == [(app, "/api/v1/workspaces/")]


async def test_a_preview_port_serves_no_admin_under_another_name(
    calls: Recorded, monkeypatch: pytest.MonkeyPatch, settings: Any
) -> None:
    """Preview ports are open to everyone, the admin only behind the gateway."""
    settings.PUBLIC_URL = "http://10.0.0.5"
    settings.PREVIEW_DOMAIN = ""
    settings.PREVIEW_PORTS = "8100-8101"
    monkeypatch.setattr(routing, "preview_asgi", _recorder("preview", calls))
    scope = _http("/admin/")
    scope["headers"] = [(b"host", b"localhost:8100")]

    await routing.application(scope, _receive, _send)

    assert calls == [("preview", "/admin/")]


def _to_preview() -> HTTPScope:
    scope = _http("/")
    scope["headers"] = [(b"host", b"abcdefghijk23456.preview.oc.test")]
    return scope


def _to_app_backend() -> HTTPScope:
    app = str(uuid.uuid4())
    claims = {"a": app, "o": str(uuid.uuid4()), "u": 1, "s": session_ref(uuid.uuid4())}
    token = signing.dumps(claims, salt=SESSION_SALT)
    scope = _http(f"/ws/app-backends/{app}/api/80/")
    scope["headers"] = [(SESSION_HEADER.encode(), token.encode())]
    return scope


def _to_desktop() -> HTTPScope:
    workspace = str(uuid.uuid4())
    grant = EntryGrant(1, session_ref(uuid.uuid4()))
    cookie = DESKTOP_TICKETS.issue_cookie(workspace, grant)
    scope = _http(f"/ws/desktop/{workspace}/vnc.html")
    scope["headers"] = [(b"cookie", f"desktop_auth={cookie}".encode())]
    return scope


def _to_mcp() -> HTTPScope:
    scope = _http("/api/v1/mcp")
    scope["headers"] = [(b"host", b"oc.test"), (b"x-api-key", b"some-key")]
    return scope


def _to_file() -> HTTPScope:
    link = tokens.LinkScope(1, str(uuid.uuid4()), str(uuid.uuid4()))
    token = tokens.issue_read_token(
        link, path="/workspace/a.png", expires_at=tokens.read_link_expiry()
    )
    return _http(f"{FILES_PREFIX}content/{token}/a.png")


@pytest.mark.parametrize(
    ("scope_of", "code"),
    [
        (_to_preview, "database_unavailable"),
        (_to_app_backend, "database_unavailable"),
        (_to_desktop, "database_unavailable"),
        (_to_mcp, "database_unavailable"),
        (_to_file, "workspace_unavailable"),
    ],
)
async def test_every_app_beside_django_answers_503_while_the_database_is_away(
    monkeypatch: pytest.MonkeyPatch,
    settings: Any,
    scope_of: Callable[[], HTTPScope],
    code: str,
) -> None:
    """Clients, browsers and proxies try a 503 again, not a 500."""
    settings.ALLOWED_HOSTS = ["oc.test"]
    settings.PUBLIC_URL = "https://oc.test"
    settings.PREVIEW_DOMAIN = "preview.oc.test"
    settings.PREVIEW_PORTS = ""
    take_database_away(monkeypatch)
    sent: list[Any] = []

    async def send(message: Any) -> None:
        sent.append(message)

    async with routing.public_mcp.running():
        await routing.application(scope_of(), _receive, send)

    start, body = sent
    assert start["status"] == 503
    assert dict(start["headers"])[b"retry-after"] == b"5"
    assert json.loads(body["body"]) == {
        "detail": "The database is not available. Try again.",
        "code": code,
    }


def _failing_files_app(
    monkeypatch: pytest.MonkeyPatch, error: Exception, *messages: dict[str, Any]
) -> None:
    """Let the app of the file links send *messages*, then fail with *error*."""

    async def app(_scope: Any, _receive: Any, send: Any) -> None:
        for message in messages:
            await send(message)
        raise error

    monkeypatch.setattr(routing, "ROUTES", (((FILES_PREFIX,), app),))


async def test_a_websocket_is_closed_for_the_moment_while_the_database_is_away(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """1013: try again later."""
    _failing_files_app(monkeypatch, InterfaceError("connection already closed"))
    send = AsyncMock()
    scope: Any = {**_http(f"{FILES_PREFIX}x"), "type": "websocket", "extensions": {}}

    await routing.application(scope, _receive, send)

    send.assert_awaited_once_with({"type": "websocket.close", "code": 1013})


@pytest.mark.parametrize(
    ("error", "messages"),
    [
        (
            OperationalError("server closed the connection unexpectedly"),
            [{"type": "http.response.start", "status": 200, "headers": []}],
        ),
        (KeyError("a bug"), []),
    ],
)
async def test_a_begun_answer_and_any_other_failure_are_left_to_the_server(
    monkeypatch: pytest.MonkeyPatch, error: Exception, messages: list[dict[str, Any]]
) -> None:
    """The server breaks the connection off, or answers 500."""
    _failing_files_app(monkeypatch, error, *messages)
    send = AsyncMock()

    with pytest.raises(type(error)):
        await routing.application(_http(f"{FILES_PREFIX}x"), _receive, send)

    assert [call.args[0] for call in send.await_args_list] == messages


async def _cut_off(
    monkeypatch: pytest.MonkeyPatch, *messages: dict[str, Any]
) -> list[dict[str, Any]]:
    """Cancel a request after its app sent *messages*; return what was sent."""
    is_waiting = asyncio.Event()

    async def app(_scope: Any, _receive: Any, send: Any) -> None:
        for message in messages:
            await send(message)
        is_waiting.set()
        await asyncio.Event().wait()

    monkeypatch.setattr(routing, "ROUTES", (((FILES_PREFIX,), app),))
    send = AsyncMock()
    request = asyncio.create_task(
        routing.application(_http(f"{FILES_PREFIX}x"), _receive, send)
    )
    await is_waiting.wait()
    request.cancel()
    with pytest.raises(asyncio.CancelledError):
        await request
    return [call.args[0] for call in send.await_args_list]


async def test_a_request_that_the_end_of_the_server_cuts_off_can_be_repeated(
    monkeypatch: pytest.MonkeyPatch, server_end: ServerEnd
) -> None:
    """Uvicorn would answer 500, which clients take for a refusal."""
    server_end.begin()

    start, body = await _cut_off(monkeypatch)

    assert start["status"] == 503
    assert dict(start["headers"])[b"retry-after"] == b"5"
    assert json.loads(body["body"]) == {
        "detail": "The server is restarting. Try again.",
        "code": "server_restarting",
    }


async def test_a_begun_answer_and_a_server_that_stays_are_left_alone(
    monkeypatch: pytest.MonkeyPatch, server_end: ServerEnd
) -> None:
    assert await _cut_off(monkeypatch) == []

    server_end.begin()
    start = {"type": "http.response.start", "status": 200, "headers": []}
    assert await _cut_off(monkeypatch, start) == [start]


async def _lifespan(messages: list[ASGIReceiveEvent]) -> list[ASGISendEvent]:
    incoming: asyncio.Queue[ASGIReceiveEvent] = asyncio.Queue()
    for message in messages:
        incoming.put_nowait(message)
    sent: list[ASGISendEvent] = []

    async def send(message: ASGISendEvent) -> None:
        sent.append(message)

    scope: LifespanScope = {
        "type": "lifespan",
        "asgi": {"version": "3.0", "spec_version": "2.0"},
    }
    await routing.application(scope, incoming.get, send)
    return sent


async def test_startup_failure_stops_the_relay_and_reports_the_reason(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The server refuses to start and learns why; nothing is left running."""
    order: list[str] = []
    monkeypatch.setattr(
        reply_routing,
        "start_runner_reply_relay",
        AsyncMock(side_effect=OSError("redis unreachable")),
    )
    monkeypatch.setattr(
        reply_routing,
        "stop_runner_reply_relay",
        AsyncMock(side_effect=lambda: order.append("stop")),
    )

    sent = await _lifespan(
        [{"type": "lifespan.startup"}, {"type": "lifespan.shutdown"}]
    )

    assert sent == [{"type": "lifespan.startup.failed", "message": "redis unreachable"}]
    assert order == ["stop"]


async def test_lifespan_starts_and_stops_the_relay_once(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Startup completes after the relay runs; shutdown stops it and returns."""
    start = AsyncMock()
    stop = AsyncMock()
    signals = AsyncMock()
    monkeypatch.setattr(reply_routing, "start_runner_reply_relay", start)
    monkeypatch.setattr(reply_routing, "stop_runner_reply_relay", stop)
    monkeypatch.setattr(routing, "wake_signals", lambda: signals)

    sent = await _lifespan(
        [{"type": "lifespan.startup"}, {"type": "lifespan.shutdown"}]
    )

    assert sent == [
        {"type": "lifespan.startup.complete"},
        {"type": "lifespan.shutdown.complete"},
    ]
    start.assert_awaited_once_with()
    stop.assert_awaited_once_with()
    signals.close.assert_awaited_once_with()


async def test_lifespan_serves_the_public_mcp_endpoint_while_up(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The MCP endpoint runs from startup to shutdown, in the lifespan task."""
    monkeypatch.setattr(reply_routing, "start_runner_reply_relay", AsyncMock())
    monkeypatch.setattr(reply_routing, "stop_runner_reply_relay", AsyncMock())
    states: list[bool] = []
    original = routing.public_mcp.running

    @asynccontextmanager
    async def running() -> AsyncGenerator[None]:
        async with original():
            states.append(True)
            yield
        states.append(False)

    monkeypatch.setattr(routing.public_mcp, "running", running)

    sent = await _lifespan(
        [{"type": "lifespan.startup"}, {"type": "lifespan.shutdown"}]
    )

    assert sent[-1] == {"type": "lifespan.shutdown.complete"}
    assert states == [True, False]
