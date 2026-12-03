"""Harness replies from runners reach only the accessor of their own workspace."""

from __future__ import annotations

import asyncio
import types
import uuid
from unittest.mock import AsyncMock

import pytest

from apps.harness.access.runner_accessor import (
    _ACCESSORS_BY_REQUEST,
    RunnerWorkspaceAccessor,
    create_harness_accessor,
)
from apps.runners.services.composition import RunnerService
from apps.runners.services.domains.file_transfer import FileTransferService
from common.generated import realtime_runner

pytestmark = pytest.mark.django_db
ARTIFACT_PATH = "/opt/opencuria/runtimes/claude-agent/2.1.321/claude"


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
def test_owner_replies_are_routed(service, runner, workspace, routed, event, hex_ids):
    """UUID comparison does not depend on hyphenated or hex formatting."""
    payload = {
        "request_id": "req",
        "workspace_id": workspace.id.hex if hex_ids else str(workspace.id),
    }

    service.runner_transport.handle_harness_reply(
        event, payload, runner_id=runner.id.hex if hex_ids else str(runner.id)
    )

    assert routed == [payload]


@pytest.mark.parametrize("sender", ["foreign", "malformed", "unknown_workspace"])
def test_replies_of_other_runners_or_workspaces_are_dropped(
    service, runner, offline_runner, workspace, routed, sender
):
    runner_id = {
        "foreign": str(offline_runner.id),
        "malformed": "not-a-uuid",
        "unknown_workspace": str(runner.id),
    }[sender]
    workspace_id = (
        str(uuid.uuid4()) if sender == "unknown_workspace" else str(workspace.id)
    )

    service.runner_transport.handle_harness_reply(
        "harness:read_file_result",
        {"request_id": "req", "workspace_id": workspace_id},
        runner_id=runner_id,
    )

    assert routed == []


def test_harness_read_chunks_are_bounded():
    """Chunks carry at most 256 KiB of clean base64 and 1..560 slices."""

    def valid(**overrides) -> bool:
        chunk = {
            "workspace_id": str(uuid.uuid4()),
            "request_id": "read-1",
            "path": "/workspace/a.txt",
            "index": 0,
            "total_chunks": 1,
            "content": "QUJD",
            **overrides,
        }
        return FileTransferService.validate_runner_file_chunk(
            "harness:read_file_chunk", chunk
        )

    exact = "A" * (256 * 1024)
    assert valid(content=exact)
    assert valid(content=" \n".join([exact]))
    for invalid in (
        {"content": exact + "AAAA"},
        {"content": ""},
        {"total_chunks": 561},
        {"index": 1},
        {"total_chunks": True},
        {"path": ""},
    ):
        assert not valid(**invalid)
    assert FileTransferService.validate_runner_file_chunk("files:list_result", {})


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
    monkeypatch.setattr("apps.runners.services.composition._runner_service", service)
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

    result = await accessor.ensure_runtime_artifact("claude-agent", "2.1.321")

    assert (result["ok"], result["version"], result["path"]) == (
        True,
        "2.1.321",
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
        accessor.ensure_runtime_artifact("claude-agent", "2.1.321")
    )
    await asyncio.sleep(0)
    reply = {
        "request_id": sent[0]["request_id"],
        "workspace_id": str(workspace.id),
        "ok": True,
        "version": "2.1.321",
        "path": ARTIFACT_PATH,
    }
    transport = artifact_reply.service.runner_transport

    transport.handle_harness_reply(
        "workspace:artifact_ensure_result", reply, runner_id=str(uuid.uuid4())
    )
    await asyncio.sleep(0)
    assert not task.done()
    await artifact_reply.handler(runner.sid, reply)

    assert (await task)["ok"] is True
    frontend.assert_not_called()
