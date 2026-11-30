"""Regression tests for the desktop ASGI proxy."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from urllib.parse import parse_qs, urlsplit

import pytest

from apps.accounts.auth_backends import get_auth_backend
from apps.organizations.models import MembershipRole
from apps.runners import kasmvnc_client
from apps.runners.desktop_proxy import (
    MAX_BROWSER_FRAME_BYTES,
    _get_desktop_proxy_target,
    _proxy_websocket,
    _user_can_access_workspace,
    _ws_proxy_loop,
    desktop_proxy_app,
    inject_kasm_idle_guard,
)
from apps.runners.desktop_tickets import (
    issue_desktop_cookie,
    issue_desktop_ticket,
    read_desktop_cookie,
)
from apps.runners.models.runners import Runner
from apps.runners.services.infra.desktop_tunnels import (
    _WS_TUNNELS,
    push_runner_ws_closed,
    push_runner_ws_frame,
    register_ws_tunnel,
    unregister_ws_tunnel,
)
from apps.runners.tests.factories import create_member, create_user
from common import realtime


@pytest.fixture(autouse=True)
def available_desktop_workspace(monkeypatch):
    """Existing isolated proxy tests model an available workspace."""
    monkeypatch.setattr(
        "apps.runners.desktop_proxy._desktop_workspace_available",
        AsyncMock(return_value=True),
    )


TARGET = {
    "runner_sid": "runner-sid",
    "runner_id": "runner-id",
    "desktop_info": {"port": 6901},
}


@pytest.fixture(autouse=True)
def fresh_client_cache(monkeypatch):
    """Verified client files are cached per process; isolate each test."""
    monkeypatch.setattr(kasmvnc_client, "_VERIFIED", {})


@pytest.fixture
def pinned_client(monkeypatch) -> dict[str, bytes]:
    """A tiny pinned client; the proxy rules do not depend on real Kasm bytes."""
    files = {
        "vnc.html": b"<html><head></head><body>kasm</body></html>",
        "dist/main.bundle.js": b"/* kasm bundle */",
    }
    digests = {path: hashlib.sha256(body).hexdigest() for path, body in files.items()}
    monkeypatch.setattr(
        kasmvnc_client, "client_files", lambda client=kasmvnc_client.KASMVNC: digests
    )
    return files


def _authorize(monkeypatch) -> None:
    monkeypatch.setattr(
        "apps.runners.desktop_proxy._user_can_access_workspace",
        AsyncMock(return_value=True),
    )
    monkeypatch.setattr(
        "apps.runners.desktop_proxy._get_desktop_proxy_target",
        AsyncMock(return_value=TARGET),
    )


def _runner_sio(monkeypatch, answer) -> AsyncMock:
    sio = AsyncMock()
    sio.call = AsyncMock(return_value=answer)
    monkeypatch.setattr("common.realtime.get_sio_server", lambda: sio)
    return sio


def _runner_answer(body: bytes, status: int = 200, headers=()) -> dict:
    return {
        "status": status,
        "headers": [list(header) for header in headers],
        "body": base64.b64encode(body).decode("ascii"),
        "body_encoding": "base64",
    }


def _scope(
    workspace_id: str,
    rest: str,
    *,
    query: bytes = b"",
    cookie: bool = True,
    method: str = "GET",
    kind: str = "http",
) -> dict:
    headers = []
    if cookie:
        value = issue_desktop_cookie(workspace_id, 1)
        headers.append((b"cookie", f"desktop_auth={value}".encode()))
    return {
        "type": kind,
        "method": method,
        "path": f"/ws/desktop/{workspace_id}{rest}",
        "query_string": query,
        "headers": headers,
        "subprotocols": [],
    }


async def _call_http(scope: dict) -> list[dict]:
    """Execute the proxy app for a single HTTP request and collect ASGI events."""
    events: list[dict] = []
    received = False

    async def receive():
        nonlocal received
        if received:
            return {"type": "http.disconnect"}
        received = True
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message: dict):
        events.append(message)

    await desktop_proxy_app(scope, receive, send)
    return events


@pytest.mark.django_db(transaction=True)
async def test_proxy_access_is_limited_to_the_workspace_owner(
    workspace, organization, monkeypatch
):
    owner = create_member(organization, workspace.created_by)
    admin = create_member(organization, role=MembershipRole.ADMIN)
    member = create_member(organization)
    workspace_id = str(workspace.id)

    assert await _user_can_access_workspace(str(owner.id), workspace_id) is True
    for user_id, target in (
        (str(admin.id), workspace_id),
        (str(member.id), workspace_id),
        (str(create_user().id), workspace_id),
        ("not-a-user", workspace_id),
        (str(owner.id), "not-a-uuid"),
        (str(owner.id), str(uuid.uuid4())),
    ):
        assert await _user_can_access_workspace(user_id, target) is False
    proxy_http = AsyncMock()
    monkeypatch.setattr(
        "apps.runners.desktop_proxy._get_desktop_proxy_target",
        AsyncMock(return_value=TARGET),
    )
    monkeypatch.setattr("apps.runners.desktop_proxy._proxy_http", proxy_http)
    ticket = issue_desktop_ticket(workspace.id, member.id)

    events = await _call_http(
        {
            **_scope(workspace_id, "/", cookie=False),
            "query_string": f"ticket={ticket}".encode(),
        }
    )

    assert (events[0]["status"], events[1]["body"]) == (404, b"Not Found")
    proxy_http.assert_not_awaited()


@pytest.mark.django_db(transaction=True)
async def test_proxy_target_needs_an_active_desktop_and_a_connected_runner(
    workspace, monkeypatch
):
    from apps.runners.services import get_runner_service

    workspace_id = str(workspace.id)
    assert await _get_desktop_proxy_target(workspace_id) is None

    desktops = dict(get_runner_service().session_store.state.desktops)
    desktops[workspace_id] = {"port": 6901}
    monkeypatch.setattr(get_runner_service().session_store.state, "desktops", desktops)
    assert await _get_desktop_proxy_target(workspace_id) == {
        "runner_id": str(workspace.runner_id),
        "runner_sid": workspace.runner.sid,
        "desktop_info": {"port": 6901},
        "guest_os": "linux",
    }

    Runner.objects.filter(pk=workspace.runner_id).update(sid="")
    assert await _get_desktop_proxy_target(workspace_id) is None
    assert await _get_desktop_proxy_target("not-a-uuid") is None


async def test_proxy_serves_only_verified_pinned_files_with_own_headers(
    monkeypatch, pinned_client
):
    """Workspace bytes reach the platform origin only as the pinned Kasm files."""
    workspace_id = str(uuid.uuid4())
    _authorize(monkeypatch)
    bundle = pinned_client["dist/main.bundle.js"]
    sio = _runner_sio(
        monkeypatch,
        _runner_answer(
            bundle,
            headers=[
                ("Set-Cookie", "desktop_auth=forged"),
                ("Content-Type", "text/html"),
                ("Location", "https://evil.example/"),
            ],
        ),
    )

    events = await _call_http(
        _scope(workspace_id, "/dist/main.bundle.js", query=b"ticket=x&token=y")
    )

    sio.call.assert_awaited_once_with(
        "desktop:proxy_http_request",
        {"workspace_id": workspace_id, "path": "/dist/main.bundle.js"},
        to="runner-sid",
        timeout=15,
    )
    assert events[0]["status"] == 200
    headers = dict(events[0]["headers"])
    assert headers[b"content-type"] == b"text/javascript; charset=utf-8"
    assert headers[b"x-content-type-options"] == b"nosniff"
    assert headers[b"content-length"] == str(len(bundle)).encode()
    assert not {b"set-cookie", b"location"} & headers.keys()
    assert events[1]["body"] == bundle

    # Verified bytes are cached by digest; other viewers never read them again.
    other = await _call_http(_scope(str(uuid.uuid4()), "/dist/main.bundle.js"))
    assert (other[0]["status"], other[1]["body"]) == (200, bundle)
    sio.call.assert_awaited_once()


@pytest.mark.parametrize(
    "answer",
    [
        _runner_answer(b"<script>parent.localStorage</script>"),
        _runner_answer(b"/* kasm bundle */", status=302),
        _runner_answer(b"/* kasm bundle */", status=404),
        {"error": "Desktop connection unavailable"},
        None,
    ],
    ids=["tampered", "redirect", "missing", "error", "no-answer"],
)
async def test_proxy_refuses_workspace_bytes_other_than_the_pinned_file(
    monkeypatch, pinned_client, answer
):
    _authorize(monkeypatch)
    _runner_sio(monkeypatch, answer)

    events = await _call_http(_scope(str(uuid.uuid4()), "/dist/main.bundle.js"))

    assert events[0]["status"] == 502
    assert events[1]["body"] == b"Bad Gateway"
    assert kasmvnc_client._VERIFIED == {}


@pytest.mark.parametrize(
    ("rest", "method", "status"),
    [
        ("/evil.html", "GET", 404),
        ("/vnc.html.bak", "GET", 404),
        ("/api/get_frame_stats", "GET", 404),
        ("/vnc.html", "POST", 405),
    ],
)
async def test_proxy_never_asks_the_workspace_for_unpinned_requests(
    monkeypatch, pinned_client, rest, method, status
):
    _authorize(monkeypatch)
    sio = _runner_sio(monkeypatch, _runner_answer(b"anything"))

    events = await _call_http(_scope(str(uuid.uuid4()), rest, method=method))

    assert events[0]["status"] == status
    sio.call.assert_not_awaited()


async def test_proxy_entry_redeems_ticket_into_cookie_and_credential_free_redirect(
    monkeypatch, settings
):
    """Mini and fullscreen viewers must never ask KasmVNC to resize X11."""
    settings.DESKTOP_COOKIE_SECURE = True
    workspace_id = str(uuid.uuid4())
    client_id = str(uuid.uuid4())
    _authorize(monkeypatch)
    ticket = issue_desktop_ticket(workspace_id, 1)
    scope = _scope(
        workspace_id,
        "/",
        cookie=False,
        query=(
            f"ticket={ticket}&resize=remote&viewer_client_id={client_id}"
            "&intent_revision=3"
        ).encode(),
    )
    scope["scheme"] = "https"

    events = await _call_http(scope)

    assert events[0]["type"] == "http.response.start"
    assert events[0]["status"] == 302
    headers = dict(events[0]["headers"])
    location = headers[b"location"].decode()
    assert "vnc.html" in location
    assert "ticket" not in location and "token" not in location
    assert "resize=scale" in location
    assert "resize=remote" not in location
    assert "autoconnect=true" in location
    redirect_query = parse_qs(urlsplit(location).query)
    assert redirect_query["clipboard_up"] == ["true"]
    assert redirect_query["clipboard_down"] == ["true"]
    assert redirect_query["clipboard_seamless"] == ["false"]
    assert redirect_query["enable_webrtc"] == ["false"]
    assert "reconnect=false" in location
    assert redirect_query["path"] == [
        f"ws/desktop/{workspace_id}/?viewer_client_id={client_id}&intent_revision=3"
    ]
    cookie = headers[b"set-cookie"].decode()
    value = cookie.split(";", 1)[0].removeprefix("desktop_auth=")
    assert read_desktop_cookie(value, workspace_id) == 1
    assert f"Path=/ws/desktop/{workspace_id}/" in cookie
    assert "HttpOnly" in cookie and "Secure" in cookie

    replay = await _call_http(scope)
    assert replay[0]["status"] == 401


@pytest.mark.parametrize(("secure", "scheme"), [(True, "http"), (False, "https")])
async def test_cookie_secure_flag_follows_the_public_url_not_the_request(
    monkeypatch, settings, secure, scheme
):
    """Behind the bundled proxy the request scope says http even for https."""
    settings.DESKTOP_COOKIE_SECURE = secure
    workspace_id = str(uuid.uuid4())
    _authorize(monkeypatch)
    _runner_sio(monkeypatch, _runner_answer(b"<html></html>"))
    ticket = issue_desktop_ticket(workspace_id, 1)
    scope = _scope(workspace_id, "/", cookie=False, query=f"ticket={ticket}".encode())
    scope["scheme"] = scheme

    events = await _call_http(scope)

    cookie = dict(events[0]["headers"])[b"set-cookie"].decode()
    assert ("Secure" in cookie) is secure


@pytest.mark.parametrize(("rest", "kind"), [("/vnc.html", "http"), ("/", "websocket")])
async def test_ticket_opens_only_the_entry_page(monkeypatch, pinned_client, rest, kind):
    workspace_id = str(uuid.uuid4())
    _authorize(monkeypatch)
    ticket = issue_desktop_ticket(workspace_id, 1)
    sent = []

    async def send(message):
        sent.append(message)

    await desktop_proxy_app(
        _scope(
            workspace_id,
            rest,
            cookie=False,
            kind=kind,
            query=f"ticket={ticket}".encode(),
        ),
        AsyncMock(),
        send,
    )

    if kind == "http":
        assert sent[0]["status"] == 401
    else:
        assert sent == [{"type": "websocket.close", "code": 4001}]


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("kind", ["http", "websocket"])
async def test_proxy_rejects_access_tokens_in_urls(user, monkeypatch, kind):
    """Platform access tokens are never accepted where URLs leak them."""
    workspace_id = str(uuid.uuid4())
    _authorize(monkeypatch)
    token = get_auth_backend().generate_tokens(user).access_token
    sent = []

    async def send(message):
        sent.append(message)

    await desktop_proxy_app(
        _scope(
            workspace_id, "/", cookie=False, kind=kind, query=f"token={token}".encode()
        ),
        AsyncMock(),
        send,
    )

    if kind == "http":
        assert sent[0]["status"] == 401
    else:
        assert sent == [{"type": "websocket.close", "code": 4001}]


async def test_runner_frames_are_forwarded_to_registered_websocket_tunnel():
    tunnel_id = uuid.uuid4().hex
    queue = register_ws_tunnel(
        tunnel_id,
        workspace_id=str(uuid.uuid4()),
        runner_id="runner-1",
    )
    try:
        await push_runner_ws_frame(
            tunnel_id,
            "runner-1",
            data=base64.b64encode(b"hello").decode("ascii"),
            encoding="base64",
        )
        await push_runner_ws_closed(tunnel_id, "runner-1", code=1001)

        first = await asyncio.wait_for(queue.get(), timeout=1)
        second = await asyncio.wait_for(queue.get(), timeout=1)

        assert first == {"type": "binary", "data": b"hello"}
        assert second == {"type": "close", "code": 1001}
    finally:
        unregister_ws_tunnel(tunnel_id)


async def test_runner_disconnect_closes_only_its_desktop_transport(monkeypatch):
    """A vanished runner transport must not leave a seemingly connected viewer."""
    import socketio

    from apps.runners import sio_server

    server = socketio.AsyncServer(async_mode="asgi")
    sio_server._register_event_handlers(server)
    service = Mock()
    monkeypatch.setattr("apps.runners.services._runner_service", service)
    old_id, new_id = uuid.uuid4().hex, uuid.uuid4().hex
    old_queue = register_ws_tunnel(
        old_id, "workspace", "runner-1", runner_sid="old-sid"
    )
    new_queue = register_ws_tunnel(
        new_id, "workspace", "runner-1", runner_sid="replacement-sid"
    )
    try:
        await server.handlers["/"]["disconnect"]("old-sid")

        assert old_queue.get_nowait() == {"type": "close", "code": 1011}
        assert new_queue.empty()
        service.runner_lifecycle.unregister_runner.assert_called_once_with("old-sid")
    finally:
        unregister_ws_tunnel(old_id)
        unregister_ws_tunnel(new_id)


async def test_runner_frames_from_wrong_runner_are_ignored():
    tunnel_id = uuid.uuid4().hex
    queue = register_ws_tunnel(
        tunnel_id,
        workspace_id=str(uuid.uuid4()),
        runner_id="runner-1",
    )
    try:
        await push_runner_ws_frame(
            tunnel_id,
            "runner-2",
            text="should-not-arrive",
        )

        with pytest.raises(asyncio.TimeoutError):
            await asyncio.wait_for(queue.get(), timeout=0.05)
    finally:
        unregister_ws_tunnel(tunnel_id)


@pytest.mark.parametrize(
    ("upstream_code", "expected_code"),
    [(1001, 1001), (1006, 1011), (5000, 1011)],
)
async def test_upstream_close_closes_runner_tunnel_and_sanitizes_code(
    monkeypatch,
    upstream_code,
    expected_code,
):
    sio = AsyncMock()
    monkeypatch.setattr("common.realtime.get_sio_server", lambda: sio)
    tunnel_id = uuid.uuid4().hex
    queue = asyncio.Queue()
    await queue.put({"type": "close", "code": upstream_code})
    sent = []

    async def receive():
        await asyncio.Event().wait()

    async def send(message):
        sent.append(message)

    await _ws_proxy_loop(
        receive,
        send,
        tunnel_id=tunnel_id,
        runner_sid="runner-sid",
        queue=queue,
    )

    sio.emit.assert_awaited_once_with(
        "desktop:proxy_ws_close",
        {"tunnel_id": tunnel_id},
        to="runner-sid",
    )
    assert sent == [{"type": "websocket.close", "code": expected_code}]


@pytest.mark.parametrize("failure_side", ["send", "receive"])
async def test_proxy_loop_failures_close_runner_tunnel_once_without_reserved_code(
    monkeypatch,
    failure_side,
    caplog,
):
    sio = AsyncMock()
    monkeypatch.setattr("common.realtime.get_sio_server", lambda: sio)
    tunnel_id = uuid.uuid4().hex
    queue = asyncio.Queue()
    if failure_side == "send":
        await queue.put({"type": "binary", "data": b"desktop-frame"})

    async def receive():
        if failure_side == "receive":
            raise RuntimeError("https://desktop.example/?token=secret-token")
        await asyncio.Event().wait()

    sent = []

    async def send(message):
        sent.append(message)
        if failure_side == "send":
            raise RuntimeError("https://desktop.example/?token=secret-token")

    await _ws_proxy_loop(
        receive,
        send,
        tunnel_id=tunnel_id,
        runner_sid="runner-sid",
        queue=queue,
    )

    sio.emit.assert_awaited_once_with(
        "desktop:proxy_ws_close",
        {"tunnel_id": tunnel_id},
        to="runner-sid",
    )
    assert not any(event.get("code") in {1005, 1006, 1015} for event in sent)
    assert "secret-token" not in caplog.text
    assert "desktop.example" not in caplog.text


async def test_client_disconnect_closes_runner_tunnel(monkeypatch):
    sio = AsyncMock()
    monkeypatch.setattr("common.realtime.get_sio_server", lambda: sio)
    tunnel_id = uuid.uuid4().hex

    async def receive():
        return {"type": "websocket.disconnect", "code": 1001}

    async def send(message):
        pass

    await _ws_proxy_loop(
        receive,
        send,
        tunnel_id=tunnel_id,
        runner_sid="runner-sid",
        queue=asyncio.Queue(),
    )

    sio.emit.assert_awaited_once_with(
        "desktop:proxy_ws_close",
        {"tunnel_id": tunnel_id},
        to="runner-sid",
    )


async def _relay_one_browser_frame(monkeypatch, frame: dict) -> tuple[AsyncMock, list]:
    sio = AsyncMock()
    monkeypatch.setattr("common.realtime.get_sio_server", lambda: sio)
    messages = iter(
        [{"type": "websocket.receive", **frame}, {"type": "websocket.disconnect"}]
    )
    sent: list[dict] = []

    async def receive():
        return next(messages)

    async def send(message):
        sent.append(message)

    await _ws_proxy_loop(
        receive, send, tunnel_id="t", runner_sid="runner-sid", queue=asyncio.Queue()
    )
    return sio, sent


async def test_largest_browser_frame_fits_one_socketio_frame(monkeypatch):
    sio, sent = await _relay_one_browser_frame(
        monkeypatch, {"bytes": b"\xff" * MAX_BROWSER_FRAME_BYTES}
    )

    event, payload = sio.emit.await_args_list[0].args
    assert event == "desktop:proxy_ws_send" and sent == []
    packet = realtime.BoundedPacket(
        realtime.socketio.packet.EVENT, data=[event, payload]
    )
    assert len(packet.encode()) < realtime.SOCKETIO_MAX_FRAME_BYTES


@pytest.mark.parametrize(
    "frame",
    [
        {"bytes": b"\0" * (MAX_BROWSER_FRAME_BYTES + 1)},
        # Each control character becomes a six-byte JSON escape.
        {"text": "\x01" * (MAX_BROWSER_FRAME_BYTES // 2)},
    ],
)
async def test_oversized_browser_frames_close_the_tunnel_unrelayed(monkeypatch, frame):
    sio, sent = await _relay_one_browser_frame(monkeypatch, frame)

    assert sent == [{"type": "websocket.close", "code": 1009}]
    sio.emit.assert_awaited_once_with(
        "desktop:proxy_ws_close", {"tunnel_id": "t"}, to="runner-sid"
    )


async def test_proxy_websocket_unregisters_tunnel_after_loop(monkeypatch):
    sio = AsyncMock()
    sio.call = AsyncMock(return_value={"ok": True})
    monkeypatch.setattr("common.realtime.get_sio_server", lambda: sio)
    monkeypatch.setattr(
        "apps.runners.desktop_proxy._ws_proxy_loop",
        AsyncMock(return_value=None),
    )
    sent = []
    registered_before = set(_WS_TUNNELS)

    async def send(message):
        sent.append(message)

    await _proxy_websocket(
        {"subprotocols": []},
        AsyncMock(),
        send,
        workspace_id=str(uuid.uuid4()),
        runner_sid="runner-sid",
        runner_id="runner-id",
        query_string="",
    )

    assert sent == [{"type": "websocket.accept"}]
    assert set(_WS_TUNNELS) == registered_before


@pytest.mark.parametrize("response", [{"ok": False}, {"ok": "true"}])
async def test_runner_rejected_handshake_never_accepts_browser(monkeypatch, response):
    """An upstream failure ACK must be handled immediately, without a fake accept."""
    sio = AsyncMock()
    sio.call.return_value = response
    monkeypatch.setattr("common.realtime.get_sio_server", lambda: sio)
    send = AsyncMock()
    await _proxy_websocket(
        {"subprotocols": []},
        AsyncMock(),
        send,
        workspace_id=str(uuid.uuid4()),
        runner_sid="runner-sid",
        runner_id="runner-id",
        query_string="",
    )
    send.assert_awaited_once_with({"type": "websocket.close", "code": 1011})
    assert sio.emit.await_args.args[0] == "desktop:proxy_ws_close"
    assert "query_string" not in sio.call.await_args.args[1]


@pytest.mark.parametrize("failure", ["timeout", "error", "cancel", "accept"])
async def test_incomplete_websocket_handshake_closes_runner_tunnel(
    monkeypatch, failure, caplog
):
    """A missing ACK or browser must not leave an invisible VNC client alive."""
    from socketio.exceptions import TimeoutError as SocketIOTimeoutError

    exceptions = {
        "timeout": SocketIOTimeoutError(),
        "error": RuntimeError("https://desktop.example/?token=secret-token"),
        "cancel": asyncio.CancelledError(),
    }
    sio = AsyncMock()
    if failure in exceptions:
        sio.call.side_effect = exceptions[failure]
    else:
        sio.call.return_value = {"ok": True}
    monkeypatch.setattr("common.realtime.get_sio_server", lambda: sio)
    sent = []
    registered_before = set(_WS_TUNNELS)

    async def send(message):
        if failure == "accept" and message["type"] == "websocket.accept":
            raise OSError("browser disconnected")
        sent.append(message)

    pending = _proxy_websocket(
        {"subprotocols": []},
        AsyncMock(),
        send,
        workspace_id=str(uuid.uuid4()),
        runner_sid="runner-sid",
        runner_id="runner-id",
        query_string="token=secret-token",
    )
    if failure == "cancel":
        with pytest.raises(asyncio.CancelledError):
            await pending
    else:
        await pending

    tunnel_id = sio.call.await_args.args[1]["tunnel_id"]
    sio.emit.assert_awaited_once_with(
        "desktop:proxy_ws_close", {"tunnel_id": tunnel_id}, to="runner-sid"
    )
    assert set(_WS_TUNNELS) == registered_before
    assert "secret-token" not in caplog.text
    assert "desktop.example" not in caplog.text


def test_viewer_guard_is_injected_once_before_the_kasm_bundle():
    """The guard also disables public STUN before KasmVNC loads."""
    original = (
        b"<html><head lang='en'><script src=\"dist/main.bundle.js\"></script>"
        b"</head></html>"
    )
    patched = inject_kasm_idle_guard(original)

    assert patched.startswith(b"<html><head lang='en'>")
    assert inject_kasm_idle_guard(patched) == patched
    assert patched.index(b"window.RTCPeerConnection=undefined;") < patched.index(
        b'<script src="dist/main.bundle.js"'
    )
    headless = inject_kasm_idle_guard(b"<!doctype html><html><body>vnc</body></html>")
    guard = headless.index(b"data-opencuria-kasm-idle-guard")
    assert headless.index(b"<!doctype html>") < guard < headless.index(b"<body>")


async def test_proxy_vnc_html_injects_idle_guard(monkeypatch, pinned_client):
    _authorize(monkeypatch)
    _runner_sio(monkeypatch, _runner_answer(pinned_client["vnc.html"]))

    events = await _call_http(_scope(str(uuid.uuid4()), "/vnc.html"))

    body = events[1]["body"]
    header_map = dict(events[0]["headers"])
    assert events[0]["status"] == 200
    assert b"data-opencuria-kasm-idle-guard" in body
    assert header_map[b"content-length"] == str(len(body)).encode()
    assert header_map[b"content-type"] == b"text/html; charset=utf-8"
    assert header_map[b"cache-control"] == b"no-store"


async def test_manual_tunnel_renews_existing_lease_and_closes_without_release(
    monkeypatch,
):
    """Live tunnel renewal does not depend on visible-tab browser timers."""
    from apps.runners.services import get_runner_service

    workspace_id, client_id = str(uuid.uuid4()), str(uuid.uuid4())
    service = get_runner_service()
    renewed = asyncio.Event()
    viewer, organization_id = SimpleNamespace(id=1), uuid.uuid4()

    async def renew(*args, **kwargs):
        assert args == (uuid.UUID(workspace_id),)
        assert kwargs["user"] is viewer
        assert kwargs["organization_id"] == organization_id
        assert kwargs["viewer_client_id"] == uuid.UUID(client_id)
        assert kwargs["intent_revision"] == 3
        renewed.set()
        return {"viewer_lease_state": "held"}

    monkeypatch.setattr(service.desktop_sessions, "renew_desktop", renew)
    stop = AsyncMock()
    monkeypatch.setattr(service.desktop_sessions, "stop_desktop", stop)
    resolve = Mock(return_value=(viewer, organization_id))
    monkeypatch.setattr(service.workspace_access, "resolve_desktop_viewer", resolve)
    sio = SimpleNamespace(emit=AsyncMock())
    monkeypatch.setattr("common.realtime.get_sio_server", lambda: sio)

    async def receive():
        await renewed.wait()
        return {"type": "websocket.disconnect"}

    await asyncio.wait_for(
        _ws_proxy_loop(
            receive,
            AsyncMock(),
            tunnel_id="renew-tunnel",
            runner_sid="sid",
            queue=asyncio.Queue(),
            workspace_id=workspace_id,
            user_id="1",
            query_string=f"viewer_client_id={client_id}&intent_revision=3",
        ),
        2,
    )
    assert renewed.is_set()
    resolve.assert_called_once_with("1", workspace_id)
    stop.assert_not_awaited()
    assert sio.emit.await_args.args[0] == "desktop:proxy_ws_close"


async def test_renew_lookup_failure_explicitly_closes_browser(monkeypatch):
    from apps.runners.exceptions import WorkspaceNotFoundError
    from apps.runners.services import get_runner_service

    service = get_runner_service()
    renew = AsyncMock()
    monkeypatch.setattr(service.desktop_sessions, "renew_desktop", renew)
    monkeypatch.setattr(
        service.workspace_access,
        "resolve_desktop_viewer",
        Mock(side_effect=WorkspaceNotFoundError("gone")),
    )
    sio = SimpleNamespace(emit=AsyncMock())
    monkeypatch.setattr("common.realtime.get_sio_server", lambda: sio)
    send = AsyncMock()

    async def receive():
        await asyncio.Event().wait()

    await asyncio.wait_for(
        _ws_proxy_loop(
            receive,
            send,
            tunnel_id="failed-renew",
            runner_sid="sid",
            queue=asyncio.Queue(),
            workspace_id=str(uuid.uuid4()),
            user_id="1",
            query_string=f"viewer_client_id={uuid.uuid4()}&intent_revision=1",
        ),
        2,
    )
    assert any(
        call.args[0]["type"] == "websocket.close" for call in send.await_args_list
    )
    assert sio.emit.await_args.args[0] == "desktop:proxy_ws_close"
    renew.assert_not_awaited()


async def test_windows_desktops_serve_only_the_pinned_novnc_client(monkeypatch):
    """QEMU displays (Windows) use upstream noVNC; Kasm files are never served."""
    novnc = {
        "vnc.html": b"<html><head></head><body>novnc</body></html>",
        "core/rfb.js": b"/* novnc rfb */",
    }
    kasm = {"dist/main.bundle.js": b"/* kasm bundle */"}

    def files(client=kasmvnc_client.KASMVNC):
        source = novnc if client == kasmvnc_client.NOVNC else kasm
        return {path: hashlib.sha256(body).hexdigest() for path, body in source.items()}

    monkeypatch.setattr(kasmvnc_client, "client_files", files)
    monkeypatch.setattr(
        "apps.runners.desktop_proxy._user_can_access_workspace",
        AsyncMock(return_value=True),
    )
    monkeypatch.setattr(
        "apps.runners.desktop_proxy._get_desktop_proxy_target",
        AsyncMock(return_value={**TARGET, "guest_os": "windows"}),
    )
    sio = _runner_sio(monkeypatch, _runner_answer(novnc["core/rfb.js"]))

    events = await _call_http(_scope(str(uuid.uuid4()), "/core/rfb.js"))
    assert (events[0]["status"], events[1]["body"]) == (200, novnc["core/rfb.js"])

    sio.call.reset_mock()
    refused = await _call_http(_scope(str(uuid.uuid4()), "/dist/main.bundle.js"))
    assert refused[0]["status"] == 404
    sio.call.assert_not_awaited()
