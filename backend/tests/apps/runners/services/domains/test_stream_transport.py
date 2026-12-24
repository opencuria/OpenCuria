"""Runner byte streams: ownership, chunk validation and authoritative ACKs."""

import uuid
from unittest.mock import AsyncMock, Mock

import pytest
import socketio
from socketio.exceptions import TimeoutError as SocketIOTimeoutError

from apps.harness.access import runner_streams
from apps.runners.models.runners import Runner
from apps.runners.realtime import sio_server
from apps.runners.services.composition import RunnerService
from apps.runners.services.domains.stream_transport import StreamTransportService
from common.generated import realtime_runner as runner_events


@pytest.mark.django_db(transaction=True)
async def test_stream_service_validation(runner, workspace, monkeypatch):
    """Only valid chunks from the workspace's runner reach a live stream."""
    transport: StreamTransportService = RunnerService().stream_transport
    good = {
        "connection_id": "connection",
        "workspace_id": str(workspace.id),
        "stream": "stdout",
        "data": "aGk=",
    }
    assert not await transport.handle_stream_reply(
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
        assert await transport.handle_stream_reply(
            event, good, runner_id=str(runner.id)
        )
    # Decoded off the event loop.
    large = {**good, "data": "AAAA" * (64 * 1024)}
    assert await transport.handle_stream_reply(
        "workspace:stream_output", large, runner_id=str(runner.id)
    )
    assert routed == [good, good, large]
    routed.clear()

    for data, owner in (
        ({**good, "data": "!!!"}, str(runner.id)),
        ({**good, "data": ""}, str(runner.id)),
        (good, str(uuid.uuid4())),
        ({**good, "workspace_id": str(uuid.uuid4())}, str(runner.id)),
    ):
        assert not await transport.handle_stream_reply(
            "workspace:stream_output", data, runner_id=owner
        )
    assert not await transport.handle_stream_reply(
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
    monkeypatch.setattr(
        "apps.runners.services.composition._root.service", RunnerService()
    )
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
        {"ok": True, "connection_id": "conn", "workspace_id": "w", "closed": True},
        {
            "ok": False,
            "connection_id": "conn",
            "workspace_id": "w",
            "closed": False,
            "error": "unverified",
        },
    ],
)
async def test_stream_control_returns_the_runner_ack(
    response: dict[str, object],
) -> None:
    """The runner's ACK is authoritative, including negative close evidence."""
    sio = Mock(call=AsyncMock(return_value=response))
    transport: StreamTransportService = RunnerService(sio_server=sio).stream_transport
    payload: runner_events.StreamClose = {
        "workspace_id": "workspace",
        "connection_id": "conn",
    }

    result = await transport.call_stream_event(
        Runner(sid="sid"), runner_events.WORKSPACE_STREAM_CLOSE, payload
    )

    assert result == response
    sio.call.assert_awaited_once_with(
        "workspace:stream_close", payload, to="sid", timeout=15
    )


async def test_stream_control_ack_off_contract_counts_as_missing() -> None:
    """An ACK without the contract's fields is no evidence (``{}``, not ok)."""
    sio = Mock(call=AsyncMock(return_value={"ok": True, "closed": True}))
    transport: StreamTransportService = RunnerService(sio_server=sio).stream_transport

    result = await transport.call_stream_event(
        Runner(sid="sid"),
        runner_events.WORKSPACE_STREAM_CLOSE,
        {"workspace_id": "workspace", "connection_id": "conn"},
    )

    assert result == {}


async def test_stream_control_ack_timeout() -> None:
    """A missing ACK fails the call instead of waiting for another protocol."""
    sio = Mock(call=AsyncMock(side_effect=SocketIOTimeoutError))
    transport: StreamTransportService = RunnerService(sio_server=sio).stream_transport

    with pytest.raises(RuntimeError, match=r"timed out.*workspace:stream_close"):
        await transport.call_stream_event(
            Runner(sid="sid"),
            runner_events.WORKSPACE_STREAM_CLOSE,
            {"workspace_id": "workspace", "connection_id": "conn"},
            ack_timeout=2,
        )
