"""Runner byte streams: ownership, routed replies and authoritative ACKs."""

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
from common.correlation_ids import new_correlation_id
from common.generated import realtime_runner as runner_events
from common.runner_reply_relay import ReplyDelivery


@pytest.mark.django_db(transaction=True)
async def test_only_the_workspaces_runner_reaches_its_streams(
    runner, workspace, monkeypatch
):
    """Replies of the owner go on to the stream, whose answer the runner gets."""
    transport: StreamTransportService = RunnerService().stream_transport
    good = {
        "connection_id": "connection",
        "workspace_id": str(workspace.id),
        "stream": "stdout",
        "data": "aGk=",
    }
    assert (
        await transport.handle_stream_reply(
            "workspace:stream_output", good, runner_id=str(runner.id)
        )
        is ReplyDelivery.CLOSED
    )  # No stream has this id.

    routed: list[tuple[str, dict[str, object]]] = []
    answers = iter([ReplyDelivery.ACCEPTED, ReplyDelivery.RETRY])

    def route(kind: str):
        async def deliver(data: dict[str, object]) -> ReplyDelivery:
            routed.append((kind, data))
            return next(answers)

        return deliver

    monkeypatch.setattr(runner_streams, "route_stream_output", route("output"))
    monkeypatch.setattr(runner_streams, "route_stream_closed", route("closed"))
    assert (
        await transport.handle_stream_reply(
            "workspace:stream_output", good, runner_id=str(runner.id)
        )
        is ReplyDelivery.ACCEPTED
    )
    assert (
        await transport.handle_stream_reply(
            "workspace:stream_closed", good, runner_id=str(runner.id)
        )
        is ReplyDelivery.RETRY
    )
    assert routed == [("output", good), ("closed", good)]
    routed.clear()

    for event, data, owner in (
        ("workspace:stream_output", good, str(uuid.uuid4())),
        ("workspace:stream_closed", good, str(uuid.uuid4())),
        (
            "workspace:stream_output",
            {**good, "workspace_id": str(uuid.uuid4())},
            str(runner.id),
        ),
        ("workspace:stream_output", {**good, "workspace_id": "w"}, str(runner.id)),
        ("workspace:stream_output", {**good, "connection_id": " "}, str(runner.id)),
        ("workspace:stream_output", [good], str(runner.id)),
        ("workspace:stream_bogus", good, str(runner.id)),
    ):
        assert (
            await transport.handle_stream_reply(event, data, runner_id=owner)
            is ReplyDelivery.CLOSED
        )
    assert routed == []


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(
    ("connection_id", "ack"),
    [
        # This process issued the id and has no such stream: it is over.
        (new_correlation_id(), {"ok": False, "closed": True, "error": "closed"}),
        # Only its own process can say that of another process's stream.
        (new_correlation_id("f" * 16), {"ok": False, "error": "unavailable"}),
    ],
    ids=["own", "foreign"],
)
async def test_only_the_owning_process_tells_that_a_stream_is_closed(
    runner, workspace, monkeypatch, connection_id, ack
):
    server = socketio.AsyncServer(async_mode="asgi")
    sio_server._register_event_handlers(server)
    server.get_session = AsyncMock(return_value={"runner_id": str(runner.id)})
    monkeypatch.setattr(
        "apps.runners.services.composition._root.service", RunnerService()
    )
    result = await server.handlers["/"]["workspace:stream_output"](
        runner.sid,
        {
            "connection_id": connection_id,
            "workspace_id": str(workspace.id),
            "stream": "stdout",
            "data": "aGk=",
        },
    )
    assert result == ack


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
