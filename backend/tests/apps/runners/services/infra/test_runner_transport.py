"""Harness replies from runners reach only the accessor of their own workspace."""

from __future__ import annotations

import asyncio
import json
import types
import uuid
from unittest.mock import AsyncMock

import pytest
import socketio

from apps.harness.access.runner_accessor import (
    _ACCESSORS_BY_REQUEST,
    RunnerWorkspaceAccessor,
    create_harness_accessor,
)
from apps.runners.exceptions import RunnerCallTimeoutError
from apps.runners.services.composition import RunnerService
from apps.runners.services.infra.runner_transport import RunnerTransportService
from common.generated import realtime_runner
from tests.support.socketio_clients import SocketIoClient

pytestmark = pytest.mark.django_db
ARTIFACT_PATH = "/opt/opencuria/runtimes/claude-agent/2.1.354/claude"


@pytest.fixture
def runner_transport(service: RunnerService) -> RunnerTransportService:
    """The runner transport domain of the RunnerService under test."""
    return service.runner_transport


@pytest.fixture
def routed(monkeypatch) -> list[dict[str, object]]:
    routed: list[dict[str, object]] = []
    monkeypatch.setattr(
        "apps.harness.access.runner_accessor.route_harness_result",
        lambda data: routed.append(data) or True,
    )
    return routed


@pytest.mark.parametrize(
    "event", ["harness:read_file_result", "harness:desktop_action_result"]
)
@pytest.mark.parametrize("hex_ids", [False, True])
def test_owner_replies_are_routed(
    service, runner_transport, runner, workspace, routed, event, hex_ids
):
    """UUID comparison does not depend on hyphenated or hex formatting."""
    payload = {
        "request_id": "req",
        "workspace_id": workspace.id.hex if hex_ids else str(workspace.id),
    }

    runner_transport.handle_harness_reply(
        event, payload, runner_id=runner.id.hex if hex_ids else str(runner.id)
    )

    assert routed == [payload]


@pytest.mark.parametrize("sender", ["foreign", "malformed", "unknown_workspace"])
def test_replies_of_other_runners_or_workspaces_are_dropped(
    service, runner_transport, runner, offline_runner, workspace, routed, sender
):
    runner_id = {
        "foreign": str(offline_runner.id),
        "malformed": "not-a-uuid",
        "unknown_workspace": str(runner.id),
    }[sender]
    workspace_id = (
        str(uuid.uuid4()) if sender == "unknown_workspace" else str(workspace.id)
    )

    runner_transport.handle_harness_reply(
        "harness:read_file_result",
        {"request_id": "req", "workspace_id": workspace_id},
        runner_id=runner_id,
    )

    assert routed == []


@pytest.fixture
def runner_reply():
    """A runner answering artifact requests the way the contract describes."""

    def answer(
        request: realtime_runner.ArtifactEnsure,
    ) -> realtime_runner.ArtifactEnsureResult:
        return {
            "workspace_id": request["workspace_id"],
            "request_id": request["request_id"],
            "ok": True,
            "path": ARTIFACT_PATH,
            "version": request["version"],
            "platform": "linux-x64",
        }

    return answer


@pytest.fixture
def artifact_reply(runner, monkeypatch):
    """The backend's registered artifact reply handler for ``runner``'s session."""
    import apps.runners.realtime.sio_server as sio_server

    service = RunnerService()
    sio = sio_server.socketio.AsyncServer(async_mode="asgi")
    sio_server._register_event_handlers(sio)
    monkeypatch.setattr("apps.runners.services.composition._root.service", service)
    monkeypatch.setattr(
        sio, "get_session", AsyncMock(return_value={"runner_id": str(runner.id)})
    )
    handler = sio.handlers["/"]["workspace:artifact_ensure_result"]
    return types.SimpleNamespace(handler=handler, service=service)


@pytest.mark.django_db(transaction=True)
async def test_artifact_rpc_round_trips_through_the_backend_reply_handler(
    runner, workspace, runner_reply, artifact_reply
):
    async def backend_emit(
        event: str, request: realtime_runner.ArtifactEnsure, *, to: str
    ) -> None:
        assert (event, to) == (realtime_runner.WORKSPACE_ARTIFACT_ENSURE, runner.sid)
        await artifact_reply.handler(runner.sid, runner_reply(request))

    artifact_reply.service.runner_transport.sio = AsyncMock()
    artifact_reply.service.runner_transport.sio.emit = AsyncMock(
        side_effect=backend_emit
    )
    accessor = await create_harness_accessor(artifact_reply.service, str(workspace.id))

    result = await accessor.ensure_runtime_artifact("claude-agent", "2.1.354")

    assert (result["ok"], result["version"], result["path"]) == (
        True,
        "2.1.354",
        ARTIFACT_PATH,
    )
    assert result["workspace_id"] == str(workspace.id)
    assert result["request_id"] not in _ACCESSORS_BY_REQUEST


@pytest.mark.django_db(transaction=True)
async def test_artifact_replies_of_a_foreign_runner_never_settle_the_waiter(
    runner, workspace, artifact_reply, frontend
):
    sent: list[dict[str, object]] = []

    async def emit(event: str, payload: dict[str, object]) -> None:
        sent.append(payload)

    accessor = RunnerWorkspaceAccessor(str(workspace.id), emit=emit)
    task = asyncio.create_task(
        accessor.ensure_runtime_artifact("claude-agent", "2.1.354")
    )
    await asyncio.sleep(0)
    reply = {
        "request_id": sent[0]["request_id"],
        "workspace_id": str(workspace.id),
        "ok": True,
        "version": "2.1.354",
        "path": ARTIFACT_PATH,
    }
    transport: RunnerTransportService = artifact_reply.service.runner_transport

    transport.handle_harness_reply(
        "workspace:artifact_ensure_result", reply, runner_id=str(uuid.uuid4())
    )
    await asyncio.sleep(0)
    assert not task.done()
    await artifact_reply.handler(runner.sid, reply)

    assert (await task)["ok"] is True
    frontend.assert_not_called()


@pytest.mark.parametrize("confirms", [True, False])
async def test_a_delivered_event_has_been_handled(runner, confirms):
    """Every runner release confirms events: its Socket.IO client does."""
    server = socketio.AsyncServer(async_mode="asgi")
    client = SocketIoClient(server)
    await client.start()
    runner.sid = client.sid
    transport = RunnerService(sio_server=server).runner_transport
    typed: realtime_runner.TerminalInput = {
        "workspace_id": "w",
        "terminal_id": "t",
        "data": "bHM=",
    }

    delivery = asyncio.create_task(
        transport.deliver(
            runner,
            realtime_runner.TERMINAL_INPUT,
            typed,
            ack_timeout=5 if confirms else 0.2,
        )
    )
    packet = await client.packet()
    number, _, event = packet.removeprefix("42").partition("[")
    assert json.loads(f"[{event}") == ["terminal:input", typed]
    assert not delivery.done()
    if confirms:
        await client.say(f"43{number}[]")
        await delivery
    else:
        with pytest.raises(RunnerCallTimeoutError):
            await delivery
    await client.stop()
