"""The git:operation RPC: request envelope, echoed results and cancellation."""

from __future__ import annotations

import asyncio
import uuid
from unittest.mock import AsyncMock

import pytest

from src.config import RunnerSettings
from src.models import WorkspaceInfo
from src.service import WorkspaceService
from src.services.git.protocol import GitResult
from tests.support.git import (
    FakeGitRuntime,
    make_repo,
)
from tests.support.interface import make_interface

# Scratch repositories must not see the host's Git configuration.
pytestmark = pytest.mark.usefixtures("git_env")


@pytest.fixture
def transport(tmp_path, tmp_path_factory):
    """Wire the production interface to a service over a scratch workspace."""
    make_repo(tmp_path / "repo")
    runtime = FakeGitRuntime(tmp_path)
    settings = RunnerSettings(state_dir=str(tmp_path_factory.mktemp("state")))
    service = WorkspaceService(runtime=runtime, settings=settings)
    workspace_id = uuid.uuid4()
    service.registry._cache[workspace_id] = WorkspaceInfo(
        workspace_id=workspace_id, instance_id="instance-1", status="running"
    )
    interface = make_interface(service, settings)
    interface._sio.emit = AsyncMock()
    handlers = interface._sio.handlers["/"]
    return interface, service, runtime, str(workspace_id), handlers


def _request(
    workspace_id: str, request_id: str | None = "git-1", **fields: object
) -> dict[str, object]:
    return {
        "workspace_id": workspace_id,
        "request_id": request_id,
        "operation": "working_diff",
        "repo_path": "/workspace/repo",
        "args": {},
        **fields,
    }


async def _blocked_service(service: WorkspaceService) -> asyncio.Event:
    started = asyncio.Event()

    async def blocked(*args: object, **kwargs: object) -> GitResult:
        started.set()
        await asyncio.Event().wait()
        raise AssertionError("the blocked operation resumed")

    service.git.execute_git_operation = blocked
    return started


async def test_operation_result_echoes_the_request(transport) -> None:
    interface, _, _, workspace_id, handlers = transport
    await handlers["git:operation"](_request(workspace_id))
    await interface._running_tasks["git:git-1"]

    event, payload = interface._sio.emit.await_args.args
    assert event == "git:operation_result"
    assert (payload["request_id"], payload["workspace_id"], payload["ok"]) == (
        "git-1",
        workspace_id,
        True,
    )
    assert "diff" in payload
    assert interface._running_tasks == {}


@pytest.mark.parametrize(
    ("fields", "code"),
    [
        (
            {"workspace_id": "not-a-uuid", "operation": "list_repos"},
            "invalid_workspace_id",
        ),
        ({"operation": None}, "invalid_request"),
        ({"operation": " "}, "invalid_request"),
        ({"operation": "rm -rf"}, "unknown_operation"),
        ({"args": ["history_limit", 2]}, "invalid_argument"),
        ({"repo_path": {"path": "/workspace/repo"}}, "invalid_argument"),
    ],
)
async def test_invalid_envelopes_get_structured_errors(transport, fields, code) -> None:
    interface, _, runtime, workspace_id, handlers = transport
    request = {**_request(workspace_id), **fields}
    if request["operation"] is None:
        del request["operation"]

    await handlers["git:operation"](request)

    event, payload = interface._sio.emit.await_args.args
    assert (event, payload["ok"], payload["code"]) == (
        "git:operation_result",
        False,
        code,
    )
    assert payload["request_id"] == "git-1"
    assert runtime.calls == []
    assert interface._running_tasks == {}


async def test_requests_without_request_id_are_only_logged(transport) -> None:
    interface, _, _, workspace_id, handlers = transport
    for request_id in (None, "", "   "):
        request = _request(workspace_id, request_id=request_id)
        if request_id is None:
            del request["request_id"]
        await handlers["git:operation"](request)
    interface._sio.emit.assert_not_awaited()
    assert interface._running_tasks == {}


async def test_duplicate_request_id_conflicts_and_cancel_emits_nothing(
    transport,
) -> None:
    interface, service, _, workspace_id, handlers = transport
    started = await _blocked_service(service)
    await handlers["git:operation"](
        _request(workspace_id, "git-dup", operation="fetch")
    )
    first = interface._running_tasks["git:git-dup"]
    await asyncio.wait_for(started.wait(), 1)

    await handlers["git:operation"](
        _request(workspace_id, "git-dup", operation="fetch")
    )
    assert interface._running_tasks["git:git-dup"] is first
    _, payload = interface._sio.emit.await_args.args
    assert (payload["code"], payload["operation"]) == ("conflict", "fetch")

    for empty in ({"request_id": ""}, {}):
        await handlers["harness:cancel"](empty)
    assert interface._running_tasks["git:git-dup"] is first
    await handlers["harness:cancel"]({"request_id": "git-dup"})
    with pytest.raises(asyncio.CancelledError):
        await first
    assert interface._running_tasks == {}
    interface._sio.emit.assert_awaited_once()


async def test_result_cannot_override_echo_keys(transport) -> None:
    interface, service, _, workspace_id, handlers = transport
    service.git.execute_git_operation = AsyncMock(
        return_value={
            "ok": True,
            "workspace_id": str(uuid.uuid4()),
            "request_id": "evil",
            "operation": "push",
        }
    )
    await handlers["git:operation"](_request(workspace_id, "git-echo"))
    await interface._running_tasks["git:git-echo"]

    _, payload = interface._sio.emit.await_args.args
    assert (payload["request_id"], payload["workspace_id"], payload["operation"]) == (
        "git-echo",
        workspace_id,
        "working_diff",
    )
