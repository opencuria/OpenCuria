"""Characterize the shared Socket.IO server and workspace event fan-out."""

from __future__ import annotations

from collections import defaultdict
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
import socketio
from django.test import override_settings

from common import realtime
from common.generated import realtime_frontend, realtime_runner


@pytest.fixture
def transport(monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    """Isolate the process singleton, the client users and subscription indexes."""
    server = SimpleNamespace(emit=AsyncMock(), close_room=AsyncMock())
    monkeypatch.setattr(realtime._server, "server", server)
    monkeypatch.setattr(realtime, "_frontend_subscriptions", defaultdict(set))
    monkeypatch.setattr(realtime, "_frontend_sid_workspaces", defaultdict(set))
    monkeypatch.setattr(realtime, "_frontend_users", {})
    return server


@pytest.mark.parametrize(
    "redis_url", ["redis://localhost:6379/0", "redis://cache:6380/2"]
)
def test_server_is_lazy_shared_and_preserves_transport_settings(
    monkeypatch: pytest.MonkeyPatch, redis_url: str
) -> None:
    """Retain one handler-free server, Redis channel and connection limits."""
    monkeypatch.setattr(realtime._server, "server", None)
    manager = Mock()
    server = Mock()
    monkeypatch.setattr(realtime.socketio, "AsyncRedisManager", manager)
    monkeypatch.setattr(realtime.socketio, "AsyncServer", server)
    manager.assert_not_called()
    server.assert_not_called()

    with override_settings(
        SIO_CORS_ALLOWED_ORIGINS=["https://chat.example.com"],
        SOCKETIO_REDIS_URL=redis_url,
    ):
        assert realtime.get_sio_server() is server.return_value
        assert realtime.get_sio_server() is server.return_value

    manager.assert_called_once_with(redis_url, channel="opencuria-runner")
    server.assert_called_once_with(
        async_mode="asgi",
        client_manager=manager.return_value,
        cors_allowed_origins=["https://chat.example.com"],
        logger=False,
        engineio_logger=False,
        serializer=realtime.BoundedPacket,
        max_http_buffer_size=realtime.SOCKETIO_MAX_FRAME_BYTES,
        monitor_clients=True,
        ping_interval=25,
        ping_timeout=20,
    )


@pytest.mark.asyncio
async def test_workspace_room_publication_does_not_require_local_subscriptions(
    transport,
):
    """An execution process can reach authorized API rooms without local sids."""
    payload: realtime_frontend.WorkspaceStatusChanged = {
        "workspace_id": "workspace",
        "status": "running",
    }
    await realtime.emit_to_frontend(
        realtime_frontend.WORKSPACE_STATUS_CHANGED, payload, "workspace"
    )
    transport.emit.assert_awaited_once_with(
        "workspace:status_changed",
        payload,
        to=["workspace:workspace", "workspace:workspace:shared"],
        namespace="/frontend",
    )


def test_subscription_indexes_are_idempotent_and_workspace_scoped(transport):
    realtime.subscribe_frontend("first", "workspace")
    realtime.subscribe_frontend("first", "workspace")
    realtime.subscribe_frontend("first", "other")
    realtime.subscribe_frontend("second", "workspace")
    assert realtime._frontend_subscriptions["workspace"] == {"first", "second"}
    realtime.unsubscribe_frontend("first", "workspace")
    realtime.unsubscribe_frontend("first", "workspace")
    assert realtime._frontend_subscriptions["workspace"] == {"second"}
    assert realtime._frontend_sid_workspaces["first"] == {"other"}
    realtime.drop_frontend("first")
    realtime.drop_frontend("first")
    assert "other" not in realtime._frontend_subscriptions
    assert realtime._frontend_subscriptions["workspace"] == {"second"}


@pytest.mark.asyncio
async def test_room_delivery_failure_does_not_abort_later_publication(transport):
    transport.emit.side_effect = [RuntimeError("connection lost"), None]
    event = realtime_frontend.HARNESS_CONVERSATIONS_CHANGED
    await realtime.emit_to_frontend(event, {"workspace_id": "one"}, "one")
    await realtime.emit_to_frontend(event, {"workspace_id": "two"}, "two")
    assert [call.kwargs["to"] for call in transport.emit.await_args_list] == [
        ["workspace:one", "workspace:one:shared"],
        ["workspace:two", "workspace:two:shared"],
    ]


@pytest.mark.asyncio
async def test_user_events_reach_both_workspace_rooms_and_every_user_room(
    transport,
):
    """One emit to every room: a client in several receives the event once."""
    payload: realtime_frontend.WorkspaceStatusChanged = {
        "workspace_id": "workspace",
        "status": "creating",
    }
    await realtime.emit_to_frontend(
        realtime_frontend.WORKSPACE_STATUS_CHANGED,
        payload,
        "workspace",
        user_ids=("7", "8"),
    )
    transport.emit.assert_awaited_once_with(
        "workspace:status_changed",
        payload,
        to=["workspace:workspace", "workspace:workspace:shared", "user:7", "user:8"],
        namespace="/frontend",
    )


def test_owners_and_members_watch_a_workspace_in_separate_rooms():
    assert realtime.workspace_room("ws") == "workspace:ws"
    assert realtime.shared_workspace_room("ws") == "workspace:ws:shared"
    assert realtime.user_room("7") == "user:7"


@pytest.mark.asyncio
async def test_client_events_reach_only_the_named_clients(transport):
    payload: realtime_frontend.TerminalOutput = {
        "workspace_id": "workspace",
        "terminal_id": "terminal",
        "data": "ls\r\n",
    }
    await realtime.emit_to_clients(
        realtime_frontend.TERMINAL_OUTPUT, payload, {"sid-a"}
    )
    transport.emit.assert_awaited_once_with(
        "terminal:output", payload, to=["sid-a"], namespace="/frontend"
    )


@pytest.mark.asyncio
async def test_client_events_without_clients_emit_nothing(transport):
    await realtime.emit_to_clients(
        realtime_frontend.TERMINAL_OUTPUT,
        {"workspace_id": "workspace", "terminal_id": "terminal", "data": "x"},
        (),
    )
    transport.emit.assert_not_awaited()


@pytest.mark.asyncio
async def test_client_delivery_failure_is_swallowed(transport):
    transport.emit.side_effect = RuntimeError("connection lost")
    await realtime.emit_to_clients(
        realtime_frontend.TERMINAL_OUTPUT,
        {"workspace_id": "workspace", "terminal_id": "terminal", "data": "x"},
        ["sid-a"],
    )
    transport.emit.assert_awaited_once()


@pytest.mark.asyncio
async def test_closing_the_shared_room_keeps_the_owner_subscriptions(transport):
    """Members leave the workspace everywhere; the owner's clients stay."""
    realtime.register_frontend("owner-tab", "1")
    realtime.register_frontend("member-tab", "2")
    realtime.register_frontend("other-member-tab", "3")
    for sid in ("owner-tab", "member-tab", "other-member-tab"):
        realtime.subscribe_frontend(sid, "workspace")
    realtime.subscribe_frontend("member-tab", "elsewhere")

    await realtime.close_shared_workspace_room("workspace", owner_id="1")

    transport.close_room.assert_awaited_once_with(
        "workspace:workspace:shared", namespace="/frontend"
    )
    assert realtime._frontend_subscriptions["workspace"] == {"owner-tab"}
    assert realtime._frontend_sid_workspaces["member-tab"] == {"elsewhere"}
    assert realtime.workspace_subscribers("workspace", "2") == set()
    assert realtime.workspace_subscribers("workspace", "1") == {"owner-tab"}


@pytest.mark.asyncio
async def test_closing_the_shared_room_of_an_unwatched_workspace(transport):
    await realtime.close_shared_workspace_room("workspace", owner_id="1")
    transport.close_room.assert_awaited_once()
    assert "workspace" not in realtime._frontend_subscriptions


def test_frame_limit_is_the_contract_limit_uvicorn_enforces() -> None:
    """One 16 MiB limit: the realtime contract, Engine.IO and --ws-max-size."""
    from pathlib import Path

    assert realtime.SOCKETIO_MAX_FRAME_BYTES == 16 * 1024 * 1024
    assert realtime.SOCKETIO_MAX_FRAME_BYTES == (
        realtime_runner.SOCKETIO_MAX_FRAME_BYTES
    )
    backend = Path(__file__).resolve().parents[2]
    entrypoint = (backend / "entrypoint.sh").read_text()
    assert "--ws-max-size $((16 * 1024 * 1024))" in entrypoint


def test_real_server_uses_the_bounded_packet_and_limit(monkeypatch) -> None:
    monkeypatch.setattr(realtime._server, "server", None)
    server = realtime.get_sio_server()
    try:
        assert server.packet_class is realtime.BoundedPacket
        assert server.eio.max_http_buffer_size == realtime.SOCKETIO_MAX_FRAME_BYTES
    finally:
        monkeypatch.setattr(realtime._server, "server", None)


def test_with_a_redis_url_events_cross_processes_on_the_shared_channel(
    monkeypatch,
) -> None:
    monkeypatch.setattr(realtime._server, "server", None)
    redis_manager = Mock(return_value=socketio.AsyncManager())
    monkeypatch.setattr(realtime.socketio, "AsyncRedisManager", redis_manager)

    with override_settings(SOCKETIO_REDIS_URL="redis://events:6379/5"):
        server = realtime.get_sio_server()

    redis_manager.assert_called_once_with(
        "redis://events:6379/5", channel=realtime.SOCKETIO_REDIS_CHANNEL
    )
    assert server.manager is redis_manager.return_value


def test_without_a_redis_url_events_stay_in_the_process(monkeypatch) -> None:
    """The test suite runs without Redis: no Redis manager, no connection."""
    monkeypatch.setattr(realtime._server, "server", None)
    redis_manager = Mock(side_effect=AssertionError("no Redis without a URL"))
    monkeypatch.setattr(realtime.socketio, "AsyncRedisManager", redis_manager)

    with override_settings(SOCKETIO_REDIS_URL=None):
        server = realtime.get_sio_server()

    assert type(server.manager) is socketio.AsyncManager


@pytest.mark.parametrize("count", [9, 10, 1000000])
def test_packets_announcing_too_many_attachments_are_rejected(count: int) -> None:
    """Rejected above the cap, whether python-socketio or the packet says so."""
    placeholder = '{"_placeholder":true,"num":0}'
    with pytest.raises(ValueError, match="attachments"):
        realtime.BoundedPacket(encoded_packet=f'5{count}-/frontend,["e",{placeholder}]')


def test_packets_within_the_attachment_cap_decode() -> None:
    placeholder = '{"_placeholder":true,"num":0}'
    most = realtime.BoundedPacket(
        encoded_packet=f'5{realtime.MAX_BINARY_ATTACHMENTS}-/frontend,["e",{placeholder}]'
    )
    assert most.attachment_count == realtime.MAX_BINARY_ATTACHMENTS
    accepted = realtime.BoundedPacket(
        encoded_packet=f'51-/frontend,["e",{placeholder}]'
    )
    assert accepted.attachment_count == 1
    assert accepted.packet_type == socketio.packet.BINARY_EVENT
    plain = realtime.BoundedPacket(encoded_packet='2/frontend,["e",{"a":1}]')
    assert (plain.namespace, plain.data) == ("/frontend", ["e", {"a": 1}])


def test_oversized_messages_fail_the_emit_not_the_connection() -> None:
    limit = realtime.SOCKETIO_MAX_FRAME_BYTES
    small = realtime.BoundedPacket(socketio.packet.EVENT, data=["e", "x" * 1024])
    encoded = small.encode()
    assert isinstance(encoded, str)
    assert encoded.startswith('2["e"')
    with pytest.raises(ValueError, match="frame limit"):
        realtime.BoundedPacket(socketio.packet.EVENT, data=["e", "x" * limit]).encode()
    # JSON escapes count: 3 MiB of control characters become 18 MiB.
    with pytest.raises(ValueError, match="frame limit"):
        realtime.BoundedPacket(
            socketio.packet.EVENT, data=["e", "\x01" * (3 * 1024 * 1024)]
        ).encode()
    with pytest.raises(ValueError, match="frame limit"):
        realtime.BoundedPacket(socketio.packet.EVENT, data=["e", b"x" * limit]).encode()
