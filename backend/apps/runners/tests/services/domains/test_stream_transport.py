"""Runner byte streams: ownership, chunk validation and authoritative ACKs."""

import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
import socketio
from socketio.exceptions import TimeoutError as SocketIOTimeoutError

from apps.harness.access import runner_streams
from apps.runners.realtime import sio_server
from apps.runners.services.composition import RunnerService


@pytest.mark.django_db(transaction=True)
async def test_stream_service_validation(runner, workspace, monkeypatch):
    """Only valid chunks from the workspace's runner reach a live stream."""
    service = RunnerService()
    good = {
        "connection_id": "connection",
        "workspace_id": str(workspace.id),
        "stream": "stdout",
        "data": "aGk=",
    }
    assert not service.stream_transport.handle_stream_reply(
        "workspace:stream_output", good, runner_id=str(runner.id)
    )  # No live accessor owns this connection.

    routed = []
    monkeypatch.setattr(
        runner_streams, "route_stream_output", lambda data: routed.append(data) or True
    )
    monkeypatch.setattr(
        runner_streams, "route_stream_closed", lambda data: routed.append(data) or True
    )
    for event in ("workspace:stream_output", "workspace:stream_closed"):
        assert service.stream_transport.handle_stream_reply(
            event, good, runner_id=str(runner.id)
        )
    assert routed == [good, good]
    routed.clear()

    for data, owner in (
        ({**good, "data": "!!!"}, str(runner.id)),
        ({**good, "data": ""}, str(runner.id)),
        (good, str(uuid.uuid4())),
        ({**good, "workspace_id": str(uuid.uuid4())}, str(runner.id)),
    ):
        assert not service.stream_transport.handle_stream_reply(
            "workspace:stream_output", data, runner_id=owner
        )
    assert not service.stream_transport.handle_stream_reply(
        "workspace:stream_bogus", good, runner_id=str(runner.id)
    )
    assert routed == []


@pytest.mark.django_db(transaction=True)
async def test_stream_output_ack_rejects_unknown_connection(
    runner, workspace, monkeypatch
):
    """A real service rejection becomes a NACK at the Socket.IO boundary."""
    server = socketio.AsyncServer(async_mode="asgi")
    sio_server._register_event_handlers(server)
    server.get_session = AsyncMock(return_value={"runner_id": str(runner.id)})
    monkeypatch.setattr("apps.runners.services.composition._runner_service", RunnerService())
    result = await server.handlers["/"]["workspace:stream_output"](
        runner.sid,
        {
            "connection_id": "no-such-connection",
            "workspace_id": str(workspace.id),
            "stream": "stdout",
            "data": "aGk=",
        },
    )
    assert result == {"ok": False}


@pytest.mark.parametrize(
    "response",
    [
        {"ok": True, "closed": True},
        {"ok": False, "closed": False, "error": "unverified"},
    ],
)
async def test_stream_control_returns_the_runner_ack(response: dict) -> None:
    """The runner's ACK is authoritative, including negative close evidence."""
    sio = SimpleNamespace(call=AsyncMock(return_value=response))
    service = RunnerService(sio_server=sio)
    payload = {"workspace_id": "workspace", "connection_id": "conn"}

    result = await service.stream_transport.call_stream_event(
        SimpleNamespace(sid="sid"), "workspace:stream_close", payload
    )

    assert result is response
    sio.call.assert_awaited_once_with(
        "workspace:stream_close", payload, to="sid", timeout=15
    )


async def test_stream_control_ack_timeout() -> None:
    """A missing ACK fails the call instead of waiting for another protocol."""
    sio = SimpleNamespace(call=AsyncMock(side_effect=SocketIOTimeoutError))
    service = RunnerService(sio_server=sio)

    with pytest.raises(RuntimeError, match="timed out.*workspace:stream_close"):
        await service.stream_transport.call_stream_event(
            SimpleNamespace(sid="sid"), "workspace:stream_close", {}, timeout=2
        )
