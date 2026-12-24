"""Tests for the ASGI routing of the backend process."""

from __future__ import annotations

import asyncio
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

from apps.runners.services import reply_routing
from config import routing

Recorded = list[tuple[str, str]]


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
    from apps.workspace_files.realtime.file_links import PREFIX

    path = f"{PREFIX}token/download"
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
