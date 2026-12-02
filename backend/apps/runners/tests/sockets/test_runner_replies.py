"""Authenticated Socket.IO routing for runner RPC and byte-stream replies."""

from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
import socketio

from apps.runners.enums import RunnerStatus
from apps.runners.realtime import sio_server
from apps.runners.services.composition import RunnerService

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
        {"connection_id": "c", "stream": "stdout", "data": "aGk="},
    ),
    ("workspace:stream_closed", "handle_stream_reply", {"connection_id": "c"}),
]


def reply_payload(event: str, workspace_id: str) -> dict:
    """Return a minimal conforming payload of reply *event*."""
    extra = next(keys for name, _, keys in REPLIES if name == event)
    payload = {"workspace_id": workspace_id, **extra}
    if "connection_id" not in extra:
        payload["request_id"] = "request"
    return payload


@pytest.fixture
def rpc_socket(monkeypatch, runner):
    """Use real runner-session validation and replace only reply consumers."""
    server = socketio.AsyncServer(async_mode="asgi")
    sio_server._register_event_handlers(server)
    server.emit = AsyncMock()
    server.get_session = AsyncMock(return_value={"runner_id": str(runner.id)})
    consumers = {method: Mock() for _, method, _ in REPLIES}
    service = SimpleNamespace(
        runner_lifecycle=RunnerService().runner_lifecycle,
        runner_transport=SimpleNamespace(
            handle_harness_reply=consumers["handle_harness_reply"]
        ),
        git_operations=SimpleNamespace(handle_git_reply=consumers["handle_git_reply"]),
        process_rpc=SimpleNamespace(handle_reply=consumers["handle_reply"]),
        stream_transport=SimpleNamespace(
            handle_stream_reply=consumers["handle_stream_reply"],
            pace_stream_reply=AsyncMock(),
        ),
    )
    monkeypatch.setattr("apps.runners.services.composition._runner_service", service)
    server.service = service
    return server, consumers


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(("event", "method"), [entry[:2] for entry in REPLIES])
@pytest.mark.parametrize("accepted", [False, True])
async def test_rpc_reply_routing(
    rpc_socket, runner, workspace, event, method, accepted
):
    """Route exact payloads to one consumer; only byte streams ACK acceptance."""
    server, consumers = rpc_socket
    consumers[method].return_value = accepted
    data = reply_payload(event, str(workspace.id))

    result = await server.handlers["/"][event](runner.sid, data)

    consumers[method].assert_called_once_with(event, data, runner_id=str(runner.id))
    for other, consumer in consumers.items():
        if other != method:
            consumer.assert_not_called()
    assert result == ({"ok": accepted} if method == "handle_stream_reply" else None)
    server.emit.assert_not_awaited()
    # Only accepted stream replies wait for their consumer before the ACK.
    if accepted and method == "handle_stream_reply":
        server.service.stream_transport.pace_stream_reply.assert_awaited_once_with(
            event, data
        )
    else:
        server.service.stream_transport.pace_stream_reply.assert_not_awaited()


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
        {"ok": False, "error": "unauthenticated"}
        if method == "handle_stream_reply"
        else None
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
    assert result == ({"ok": False} if method == "handle_stream_reply" else None)
