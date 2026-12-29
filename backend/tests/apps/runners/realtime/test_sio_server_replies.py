"""Authenticated Socket.IO routing for runner RPC and byte-stream replies."""

from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
import socketio
from django.db import OperationalError

from apps.runners.enums import RunnerStatus
from apps.runners.realtime import sio_server
from apps.runners.services.composition import RunnerService
from common.correlation_ids import new_correlation_id
from common.runner_reply_relay import ReplyDelivery

#: Each reply event, its consumer and the event-specific keys of a minimal
#: payload that conforms to the contract (beside workspace_id and request_id).
REPLIES = [
    ("harness:exec_wait_result", "handle_harness_reply", {}),
    ("harness:read_file_result", "handle_harness_reply", {"path": "/f"}),
    (
        "harness:read_file_chunk",
        "handle_harness_reply",
        {"path": "/f", "index": 0, "total_chunks": 1, "content": "aGk="},
    ),
    ("harness:write_file_result", "handle_harness_reply", {"path": "/f"}),
    ("harness:list_result", "handle_harness_reply", {"path": "/", "entries": []}),
    ("harness:desktop_action_result", "handle_harness_reply", {}),
    ("workspace:artifact_ensure_result", "handle_harness_reply", {"ok": True}),
    ("git:operation_result", "handle_git_reply", {"operation": "status"}),
    ("harness:process_start_result", "handle_reply", {"process_id": "p"}),
    ("harness:process_list_result", "handle_reply", {"processes": []}),
    ("harness:process_get_result", "handle_reply", {}),
    ("harness:process_stop_result", "handle_reply", {}),
    ("harness:process_verify_result", "handle_reply", {"processes": []}),
    (
        "workspace:stream_output",
        "handle_stream_reply",
        {"connection_id": "", "stream": "stdout", "data": "aGk="},
    ),
    ("workspace:stream_closed", "handle_stream_reply", {"connection_id": ""}),
]


STREAM = "handle_stream_reply"
CHUNK = "harness:read_file_chunk"


def reply_payload(event: str, workspace_id: str) -> dict[str, object]:
    """Return a minimal conforming payload of a reply to this process."""
    extra = next(keys for name, _, keys in REPLIES if name == event)
    correlation = "connection_id" if "connection_id" in extra else "request_id"
    return {"workspace_id": workspace_id, **extra, correlation: new_correlation_id()}


@pytest.fixture
def rpc_socket(monkeypatch, runner):
    """Use real runner-session validation and replace only reply consumers."""
    server = socketio.AsyncServer(async_mode="asgi")
    sio_server._register_event_handlers(server)
    server.emit = AsyncMock()
    server.get_session = AsyncMock(
        return_value={"runner_id": str(runner.id), "resumes": True}
    )
    consumers = {method: Mock() for _, method, _ in REPLIES}
    consumers[STREAM] = AsyncMock()
    service = SimpleNamespace(
        runner_lifecycle=RunnerService().runner_lifecycle,
        runner_transport=SimpleNamespace(
            handle_harness_reply=consumers["handle_harness_reply"]
        ),
        git_operations=SimpleNamespace(handle_git_reply=consumers["handle_git_reply"]),
        process_rpc=SimpleNamespace(handle_reply=consumers["handle_reply"]),
        stream_transport=SimpleNamespace(handle_stream_reply=consumers[STREAM]),
    )
    monkeypatch.setattr("apps.runners.services.composition._root.service", service)
    return server, consumers


RPC_REPLIES = [entry[:2] for entry in REPLIES if entry[1] != STREAM]
STREAM_REPLIES = [entry[0] for entry in REPLIES if entry[1] == STREAM]


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(("event", "method"), RPC_REPLIES)
@pytest.mark.parametrize("taken", [False, True])
async def test_an_rpc_reply_reaches_one_consumer(
    rpc_socket, runner, workspace, event, method, taken
):
    """A result nobody waits for is confirmed here, a taken one by its taker."""
    server, consumers = rpc_socket
    consumers[method].return_value = taken
    data = reply_payload(event, str(workspace.id))

    assert await server.handlers["/"][event](runner.sid, data) is None

    consumers[method].assert_called_once_with(event, data, runner_id=str(runner.id))
    for other, consumer in consumers.items():
        if other != method:
            consumer.assert_not_called()
    if taken or event == CHUNK:
        server.emit.assert_not_awaited()
    else:
        server.emit.assert_awaited_once_with(
            "request:ack", {"request_ids": [data["request_id"]]}, to=runner.sid
        )


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("reason", ["older_runner", "consumer_fails", "owner_away"])
async def test_replies_that_are_not_confirmed(rpc_socket, runner, workspace, reason):
    """The runner keeps what may still be wanted; older ones keep nothing."""
    server, consumers = rpc_socket
    event = "git:operation_result"
    consumer = consumers["handle_git_reply"]
    consumer.return_value = False
    data = reply_payload(event, str(workspace.id))
    if reason == "older_runner":
        server.get_session.return_value = {"runner_id": str(runner.id)}
    elif reason == "consumer_fails":
        consumer.side_effect = OSError("no database")
    else:
        data["request_id"] = new_correlation_id("another")

    await server.handlers["/"][event](runner.sid, data)

    assert consumer.call_count == (0 if reason == "owner_away" else 1)
    server.emit.assert_not_awaited()


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("event", STREAM_REPLIES)
@pytest.mark.parametrize(
    ("delivery", "ack"),
    [
        (ReplyDelivery.ACCEPTED, {"ok": True}),
        (ReplyDelivery.RETRY, {"ok": False, "error": "unavailable"}),
        (ReplyDelivery.CLOSED, {"ok": False, "closed": True, "error": "closed"}),
    ],
)
async def test_a_stream_reply_is_answered_with_what_became_of_it(
    rpc_socket, runner, workspace, event, delivery, ack
):
    server, consumers = rpc_socket
    consumers[STREAM].return_value = delivery
    data = reply_payload(event, str(workspace.id))

    assert await server.handlers["/"][event](runner.sid, data) == ack

    consumers[STREAM].assert_awaited_once_with(event, data, runner_id=str(runner.id))
    server.emit.assert_not_awaited()


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(("event", "method"), [entry[:2] for entry in REPLIES])
async def test_a_reply_stays_with_the_runner_while_its_session_cannot_be_checked(
    rpc_socket, runner, workspace, monkeypatch, event, method
):
    """Nothing is confirmed or called closed without the database."""
    server, consumers = rpc_socket
    monkeypatch.setattr(sio_server, "_SESSION_CHECK_SECONDS", 0)
    monkeypatch.setattr(
        sio_server.get_runner_service().runner_lifecycle,
        "is_current_runner_session",
        Mock(side_effect=OperationalError("away")),
    )

    result = await server.handlers["/"][event](
        runner.sid, reply_payload(event, str(workspace.id))
    )

    for consumer in consumers.values():
        consumer.assert_not_called()
    assert result == (
        {"ok": False, "error": "unavailable"} if method == STREAM else None
    )
    server.emit.assert_not_awaited()


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(("event", "method"), [entry[:2] for entry in REPLIES])
@pytest.mark.parametrize("rejected", ["unauthenticated", "stale_sid", "offline"])
async def test_rpc_reply_rejects_invalid_session(
    rpc_socket, runner, event, method, rejected
):
    """Every reply requires the current authenticated, online runner session."""
    server, consumers = rpc_socket
    sid = runner.sid
    if rejected == "unauthenticated":
        server.get_session.return_value = {}
    elif rejected == "stale_sid":
        sid = "previous-runner-connection"
    else:
        runner.status = RunnerStatus.OFFLINE
        runner.save(update_fields=["status"])

    result = await server.handlers["/"][event](sid, {"ok": True})

    for consumer in consumers.values():
        consumer.assert_not_called()
    assert result == (
        {"ok": False, "error": "unauthenticated"} if method == STREAM else None
    )
    server.emit.assert_not_awaited()


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(("event", "method"), [entry[:2] for entry in REPLIES])
async def test_rpc_reply_rejects_payloads_off_contract(
    rpc_socket, runner, workspace, event, method
):
    """A reply missing a required key, or with a wrong type, never routes."""
    server, consumers = rpc_socket
    data = {**reply_payload(event, str(workspace.id)), "workspace_id": 7}

    result = await server.handlers["/"][event](runner.sid, data)

    for consumer in consumers.values():
        consumer.assert_not_called()
    assert result == ({"ok": False, "error": "invalid"} if method == STREAM else None)
