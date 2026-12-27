"""Desktop WebSocket tunnels between browsers and runners."""

from __future__ import annotations

import asyncio
import base64
import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from apps.runners.realtime.desktop_stream import (
    MAX_BROWSER_FRAME_BYTES,
    ClientMessage,
    DesktopScope,
    DesktopTarget,
    DesktopTunnel,
    ServerEvent,
    proxy_websocket,
    retire_runner_tunnel,
    ws_proxy_loop,
)
from apps.runners.services.infra.desktop_tunnels import (
    _WS_TUNNELS,
    push_runner_ws_closed,
    push_runner_ws_frame,
    register_ws_tunnel,
    unregister_ws_tunnel,
)
from common import realtime
from tests.support.rendered_logs import SECRET, rendered_logs

#: A browser WebSocket without subprotocols.
WEBSOCKET_SCOPE: DesktopScope = {"type": "websocket", "subprotocols": []}

#: A proxied desktop URL with a token; it must never reach a log line.
LEAKED_URL = f"https://desktop.example/?token={SECRET}"


@pytest.fixture(autouse=True)
def available_desktop_workspace(monkeypatch):
    """Existing isolated proxy tests model an available workspace."""
    for module in ("desktop_proxy", "desktop_stream"):
        monkeypatch.setattr(
            f"apps.runners.realtime.{module}.desktop_workspace_available",
            AsyncMock(return_value=True),
        )


async def test_runner_frames_reach_only_the_tunnel_of_their_runner():
    tunnel_id = uuid.uuid4().hex
    queue = register_ws_tunnel(
        tunnel_id, workspace_id=str(uuid.uuid4()), runner_id="runner-1"
    )
    try:
        await push_runner_ws_frame(tunnel_id, "runner-2", text="should-not-arrive")
        await push_runner_ws_frame(
            tunnel_id,
            "runner-1",
            data=base64.b64encode(b"hello").decode("ascii"),
            encoding="base64",
        )
        await push_runner_ws_closed(tunnel_id, "runner-1", code=1001)

        assert queue.get_nowait() == {"type": "binary", "data": b"hello"}
        assert queue.get_nowait() == {"type": "close", "code": 1001}
        assert queue.empty()
    finally:
        unregister_ws_tunnel(tunnel_id)


async def test_runner_disconnect_closes_only_its_desktop_transport(monkeypatch):
    """A vanished runner transport must not leave a seemingly connected viewer."""
    import socketio

    from apps.runners.realtime import sio_server

    server = socketio.AsyncServer(async_mode="asgi")
    sio_server._register_event_handlers(server)
    service = Mock()
    monkeypatch.setattr("apps.runners.services.composition._root.service", service)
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

    async def receive() -> ClientMessage:
        await asyncio.Event().wait()
        raise AssertionError("the browser never sends")

    async def send(message: ServerEvent) -> None:
        sent.append(message)

    await ws_proxy_loop(
        receive,
        send,
        DesktopTunnel(tunnel_id=tunnel_id, runner_sid="runner-sid", queue=queue),
    )

    sio.emit.assert_awaited_once_with(
        "desktop:proxy_ws_close",
        {"tunnel_id": tunnel_id},
        to="runner-sid",
    )
    assert sent == [{"type": "websocket.close", "code": expected_code}]


@pytest.mark.parametrize(
    "failure_side", ["send", "receive", "client_disconnect", "client_gone"]
)
async def test_proxy_loop_endings_close_runner_tunnel_once_without_reserved_code(
    monkeypatch,
    failure_side,
):
    sio = AsyncMock()
    monkeypatch.setattr("common.realtime.get_sio_server", lambda: sio)
    tunnel_id = uuid.uuid4().hex
    queue = asyncio.Queue()
    if failure_side in {"send", "client_gone"}:
        await queue.put({"type": "binary", "data": b"desktop-frame"})

    async def receive() -> ClientMessage:
        if failure_side == "receive":
            raise RuntimeError(LEAKED_URL)
        if failure_side == "client_disconnect":
            return {"type": "websocket.disconnect", "code": 1001}
        await asyncio.Event().wait()
        raise AssertionError("the browser never sends")

    sent = []

    async def send(message: ServerEvent) -> None:
        sent.append(message)
        if failure_side == "send":
            raise RuntimeError(LEAKED_URL)
        if failure_side == "client_gone":
            raise OSError("the browser left")

    with rendered_logs() as logs:
        await ws_proxy_loop(
            receive,
            send,
            DesktopTunnel(tunnel_id=tunnel_id, runner_sid="runner-sid", queue=queue),
        )

    sio.emit.assert_awaited_once_with(
        "desktop:proxy_ws_close",
        {"tunnel_id": tunnel_id},
        to="runner-sid",
    )
    assert not any(event.get("code") in {1005, 1006, 1015} for event in sent)
    if failure_side in {"send", "receive"}:
        logs.assert_secret_safe("desktop_websocket_proxy_task_failed")
    else:
        assert "desktop_websocket_proxy_task_failed" not in logs.text
    assert "desktop.example" not in logs.text


async def _relay_one_browser_frame(
    monkeypatch, frame: ClientMessage
) -> tuple[AsyncMock, list[ServerEvent]]:
    sio = AsyncMock()
    monkeypatch.setattr("common.realtime.get_sio_server", lambda: sio)
    received: ClientMessage = {**frame, "type": "websocket.receive"}
    messages = iter([received, ClientMessage(type="websocket.disconnect")])
    sent: list[ServerEvent] = []

    async def receive() -> ClientMessage:
        return next(messages)

    async def send(message: ServerEvent) -> None:
        sent.append(message)

    await ws_proxy_loop(
        receive,
        send,
        DesktopTunnel(tunnel_id="t", runner_sid="runner-sid", queue=asyncio.Queue()),
    )
    return sio, sent


async def test_largest_browser_frame_fits_one_socketio_frame(monkeypatch):
    sio, sent = await _relay_one_browser_frame(
        monkeypatch,
        {"type": "websocket.receive", "bytes": b"\xff" * MAX_BROWSER_FRAME_BYTES},
    )

    event, payload = sio.emit.await_args_list[0].args
    assert event == "desktop:proxy_ws_send"
    assert sent == []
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


def _runner_server(*, holds_runner: bool = True) -> AsyncMock:
    """The process's Socket.IO server; it may hold the runner's connection."""
    sio = AsyncMock()
    sio.manager = Mock(is_connected=Mock(return_value=holds_runner))
    return sio


async def test_a_runner_of_another_api_process_gets_no_tunnel(monkeypatch):
    """Its frames would arrive there, and the browser would wait for good."""
    sio = _runner_server(holds_runner=False)
    monkeypatch.setattr("common.realtime.get_sio_server", lambda: sio)
    registered_before = set(_WS_TUNNELS)
    send = AsyncMock()

    await proxy_websocket(
        WEBSOCKET_SCOPE,
        AsyncMock(),
        send,
        DesktopTarget(
            workspace_id=str(uuid.uuid4()),
            runner_sid="runner-sid",
            runner_id="runner-id",
            query_string="",
        ),
    )

    sio.manager.is_connected.assert_called_once_with("runner-sid", "/")
    send.assert_awaited_once_with({"type": "websocket.close", "code": 1011})
    sio.call.assert_not_awaited()
    assert set(_WS_TUNNELS) == registered_before


async def test_proxy_websocket_unregisters_tunnel_after_loop(monkeypatch):
    sio = _runner_server()
    sio.call = AsyncMock(return_value={"ok": True})
    monkeypatch.setattr("common.realtime.get_sio_server", lambda: sio)
    monkeypatch.setattr(
        "apps.runners.realtime.desktop_stream.ws_proxy_loop",
        AsyncMock(return_value=None),
    )
    sent = []
    registered_before = set(_WS_TUNNELS)

    async def send(message: ServerEvent) -> None:
        sent.append(message)

    await proxy_websocket(
        WEBSOCKET_SCOPE,
        AsyncMock(),
        send,
        DesktopTarget(
            workspace_id=str(uuid.uuid4()),
            runner_sid="runner-sid",
            runner_id="runner-id",
            query_string="",
        ),
    )

    assert sent == [{"type": "websocket.accept"}]
    assert set(_WS_TUNNELS) == registered_before


@pytest.mark.parametrize("response", [{"ok": False}, {"ok": "true"}])
async def test_runner_rejected_handshake_never_accepts_browser(monkeypatch, response):
    """An upstream failure ACK must be handled immediately, without a fake accept."""
    sio = _runner_server()
    sio.call.return_value = response
    monkeypatch.setattr("common.realtime.get_sio_server", lambda: sio)
    send = AsyncMock()
    await proxy_websocket(
        WEBSOCKET_SCOPE,
        AsyncMock(),
        send,
        DesktopTarget(
            workspace_id=str(uuid.uuid4()),
            runner_sid="runner-sid",
            runner_id="runner-id",
            query_string="",
        ),
    )
    send.assert_awaited_once_with({"type": "websocket.close", "code": 1011})
    assert sio.emit.await_args.args[0] == "desktop:proxy_ws_close"
    assert "query_string" not in sio.call.await_args.args[1]


@pytest.mark.parametrize("failure", ["timeout", "error", "cancel", "accept"])
async def test_incomplete_websocket_handshake_closes_runner_tunnel(
    monkeypatch, failure
):
    """A missing ACK or browser must not leave an invisible VNC client alive."""
    from socketio.exceptions import TimeoutError as SocketIOTimeoutError

    exceptions = {
        "timeout": SocketIOTimeoutError(),
        "error": RuntimeError(LEAKED_URL),
        "cancel": asyncio.CancelledError(),
    }
    sio = _runner_server()
    if failure in exceptions:
        sio.call.side_effect = exceptions[failure]
    else:
        sio.call.return_value = {"ok": True}
    monkeypatch.setattr("common.realtime.get_sio_server", lambda: sio)
    sent = []
    registered_before = set(_WS_TUNNELS)

    async def send(message: ServerEvent) -> None:
        if failure == "accept" and message["type"] == "websocket.accept":
            raise OSError("browser disconnected")
        sent.append(message)

    pending = proxy_websocket(
        WEBSOCKET_SCOPE,
        AsyncMock(),
        send,
        DesktopTarget(
            workspace_id=str(uuid.uuid4()),
            runner_sid="runner-sid",
            runner_id="runner-id",
            query_string="token=secret-token",
        ),
    )
    with rendered_logs() as captured:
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
    if failure in {"error", "accept"}:
        captured.assert_secret_safe(
            "desktop_websocket_proxy_failed",
            error="RuntimeError" if failure == "error" else "OSError",
        )
    assert SECRET not in captured.text
    assert "desktop.example" not in captured.text


async def test_a_failed_tunnel_retirement_is_logged_without_text(monkeypatch):
    sio = AsyncMock()
    sio.emit.side_effect = OSError(f"redis said {SECRET}")
    monkeypatch.setattr("common.realtime.get_sio_server", lambda: sio)

    with rendered_logs() as logs:
        await retire_runner_tunnel("runner-sid", "tunnel")

    logs.assert_secret_safe("desktop_tunnel_close_failed", error="OSError")


async def test_manual_tunnel_renews_existing_lease_and_closes_without_release(
    monkeypatch,
):
    """Live tunnel renewal does not depend on visible-tab browser timers."""
    from apps.runners.services.composition import get_runner_service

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

    async def receive() -> ClientMessage:
        await renewed.wait()
        return {"type": "websocket.disconnect"}

    await asyncio.wait_for(
        ws_proxy_loop(
            receive,
            AsyncMock(),
            DesktopTunnel(
                tunnel_id="renew-tunnel",
                runner_sid="sid",
                queue=asyncio.Queue(),
                workspace_id=workspace_id,
                user_id="1",
                query_string=f"viewer_client_id={client_id}&intent_revision=3",
            ),
        ),
        2,
    )
    assert renewed.is_set()
    resolve.assert_called_once_with("1", workspace_id)
    stop.assert_not_awaited()
    assert sio.emit.await_args.args[0] == "desktop:proxy_ws_close"


async def test_renew_lookup_failure_explicitly_closes_browser(monkeypatch):
    from apps.runners.exceptions import WorkspaceNotFoundError
    from apps.runners.services.composition import get_runner_service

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

    async def receive() -> ClientMessage:
        await asyncio.Event().wait()
        raise AssertionError("the browser never sends")

    await asyncio.wait_for(
        ws_proxy_loop(
            receive,
            send,
            DesktopTunnel(
                tunnel_id="failed-renew",
                runner_sid="sid",
                queue=asyncio.Queue(),
                workspace_id=str(uuid.uuid4()),
                user_id="1",
                query_string=f"viewer_client_id={uuid.uuid4()}&intent_revision=1",
            ),
        ),
        2,
    )
    assert any(
        call.args[0]["type"] == "websocket.close" for call in send.await_args_list
    )
    assert sio.emit.await_args.args[0] == "desktop:proxy_ws_close"
    renew.assert_not_awaited()
