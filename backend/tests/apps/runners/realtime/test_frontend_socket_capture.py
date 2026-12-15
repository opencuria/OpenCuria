"""Frontend capture conflicts complete client requests without bypassing auth."""

from __future__ import annotations

import uuid
from collections import defaultdict
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, call

import pytest
import socketio

from apps.runners.realtime import frontend_socket
from apps.runners.repositories.workspaces import WorkspaceRepository
from apps.runners.services.composition import RunnerRepositories, RunnerService
from apps.runners.services.session_state import TerminalRoute
from common import realtime
from common.generated import realtime_frontend as frontend_events
from common.workspace_lifecycle import WorkspaceStatus
from common.workspace_sharing import WorkspaceAccess
from tests.apps.runners.support.workflows import mocked_repository

# The completion events the clients wait for when a relay is refused.
RELAYS = [
    ("terminal_input", "forward_terminal_input", "terminal:error"),
    ("terminal_resize", "forward_terminal_resize", "terminal:error"),
    ("terminal_close", "forward_terminal_close", "terminal:error"),
    ("files_list", "forward_files_list", "files:list_result"),
    ("files_find", "forward_files_find", "files:find_result"),
]


@pytest.fixture
def capture_socket(monkeypatch):
    server = socketio.AsyncServer(async_mode="asgi")
    frontend_socket.register_frontend_handlers(server)
    server.emit = AsyncMock()
    server.enter_room = AsyncMock()
    server.leave_room = AsyncMock()
    server.get_session = AsyncMock(return_value={"user_id": "123"})
    access = AsyncMock(return_value=WorkspaceAccess.OWNER)
    monkeypatch.setattr(frontend_socket, "_frontend_user_access", access)
    monkeypatch.setattr(realtime, "_frontend_subscriptions", defaultdict(set))
    monkeypatch.setattr(realtime, "_frontend_sid_workspaces", defaultdict(set))
    workspace = SimpleNamespace(
        id=uuid.uuid4(),
        status=WorkspaceStatus.RUNNING,
        active_operation="capturing_image",
        current_task_id=uuid.uuid4(),
        runner=SimpleNamespace(id=uuid.uuid4(), is_online=True),
    )
    workspaces = Mock()
    workspaces.get_by_id.return_value = workspace
    service = RunnerService(
        sio_server=server,
        repositories=RunnerRepositories(
            workspaces=mocked_repository(WorkspaceRepository, workspaces)
        ),
    )
    service.runner_transport.emit_to_runner = AsyncMock()
    # The caller started the terminal its requests drive.
    service.terminal_sessions.state.terminals["terminal-1"] = TerminalRoute(
        workspace_id=str(workspace.id),
        runner_id=str(workspace.runner.id),
        owners={"caller"},
        user_id="123",
    )
    monkeypatch.setattr("apps.runners.services.composition._root.service", service)
    monkeypatch.setattr(realtime, "get_sio_server", lambda: server)
    return server, service, workspace, access


#: Request keys each completion repeats, as its contract declares them.
ECHOED = {
    "terminal:error": ("workspace_id", "terminal_id"),
    "files:list_result": ("workspace_id", "request_id", "path"),
    "files:find_result": ("workspace_id", "request_id", "query"),
}


def request(workspace):
    return {
        "workspace_id": str(workspace.id),
        "request_id": "request-1",
        "upload_id": "upload-1",
        "terminal_id": "terminal-1",
        "path": "/workspace/test.txt",
        "query": "test",
        "data": "echo test",
        "content": "dGVzdA==",
        "index": 0,
        "total_chunks": 1,
    }


@pytest.mark.asyncio
@pytest.mark.parametrize(("event", "method", "result_event"), RELAYS)
async def test_capture_conflict_completes_request_once(
    capture_socket, event, method, result_event
):
    server, service, workspace, access = capture_socket
    data = request(workspace)
    await server.handlers["/frontend"][f"frontend:{event}"]("caller", data)

    access.assert_awaited_once_with(123, str(workspace.id))
    service.runner_transport.emit_to_runner.assert_not_awaited()
    server.emit.assert_awaited_once()
    args, kwargs = server.emit.await_args
    assert args[0] == result_event
    assert kwargs == {"to": "caller", "namespace": "/frontend"}
    payload = args[1]
    for key in ECHOED[result_event]:
        assert payload[key] == data[key]
    assert "captur" in payload["error"]
    assert payload["code"] == "conflict"
    if result_event == "files:list_result":
        assert payload["entries"] == []
    elif result_event == "files:find_result":
        assert payload["paths"] == []
        assert payload["truncated"] is False


@pytest.mark.asyncio
@pytest.mark.parametrize(("event", "method", "result_event"), RELAYS)
@pytest.mark.parametrize(
    ("authenticated", "granted"),
    [(False, None), (True, None), (True, WorkspaceAccess.PREVIEWS)],
)
async def test_unauthorized_capture_requests_are_silently_dropped(
    capture_socket, event, method, result_event, authenticated, granted
):
    """Strangers and members who may only open previews never reach the service."""
    server, service, workspace, access = capture_socket
    server.get_session.return_value = {"user_id": "123"} if authenticated else {}
    access.return_value = granted
    dispatch = AsyncMock()
    service_lookup = Mock(return_value=service)
    # A rejected request must never inspect capture state or enter the service.
    setattr(service, method, dispatch)
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(frontend_socket, "get_runner_service", service_lookup)
        await server.handlers["/frontend"][f"frontend:{event}"](
            "caller", request(workspace)
        )
    service_lookup.assert_not_called()
    dispatch.assert_not_awaited()
    service.runner_transport.emit_to_runner.assert_not_awaited()
    server.emit.assert_not_awaited()
    if not authenticated:
        access.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize(("event", "method", "result_event"), RELAYS)
async def test_normal_requests_dispatch_once(
    capture_socket, event, method, result_event
):
    server, service, workspace, access = capture_socket
    workspace.active_operation = ""
    workspace.current_task_id = None
    await server.handlers["/frontend"][f"frontend:{event}"](
        "caller", request(workspace)
    )
    access.assert_awaited_once()
    service.runner_transport.emit_to_runner.assert_awaited_once()
    server.emit.assert_not_awaited()


@pytest.mark.asyncio
async def test_capture_allows_subscriptions_and_status_delivery(capture_socket):
    server, service, workspace, _access = capture_socket
    # Without a terminal, leaving the workspace closes nothing on the runner.
    service.terminal_sessions.state.terminals.clear()
    workspace_id = str(workspace.id)
    data = {"workspace_id": workspace_id}
    handlers = server.handlers["/frontend"]
    await handlers["frontend:subscribe_workspace"]("caller", data)
    server.enter_room.assert_awaited_once_with(
        "caller", f"workspace:{workspace_id}", namespace="/frontend"
    )
    assert realtime._frontend_subscriptions[workspace_id] == {"caller"}
    assert realtime._frontend_sid_workspaces["caller"] == {workspace_id}
    status: frontend_events.WorkspaceStatusChanged = {
        "workspace_id": workspace_id,
        "status": "running",
    }
    await realtime.emit_to_frontend(
        frontend_events.WORKSPACE_STATUS_CHANGED, status, workspace_id
    )
    server.emit.assert_awaited_once_with(
        "workspace:status_changed",
        status,
        to=[f"workspace:{workspace_id}", f"workspace:{workspace_id}:shared"],
        namespace="/frontend",
    )
    await handlers["frontend:unsubscribe_workspace"]("caller", data)
    assert server.leave_room.await_args_list == [
        call("caller", f"workspace:{workspace_id}", namespace="/frontend"),
        call("caller", f"workspace:{workspace_id}:shared", namespace="/frontend"),
    ]
    assert workspace_id not in realtime._frontend_subscriptions
    assert not realtime._frontend_sid_workspaces["caller"]
    service.runner_transport.emit_to_runner.assert_not_awaited()


@pytest.mark.asyncio
async def test_unrelated_service_errors_are_not_swallowed(capture_socket):
    server, service, workspace, _ = capture_socket
    service.terminal_sessions.forward_terminal_input = AsyncMock(
        side_effect=RuntimeError("unexpected")
    )
    with pytest.raises(RuntimeError, match="unexpected"):
        await server.handlers["/frontend"]["frontend:terminal_input"](
            "caller", request(workspace)
        )
    server.emit.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("granted", [None, WorkspaceAccess.PREVIEWS])
async def test_unauthorized_subscription_cannot_join_workspace_room(
    capture_socket, granted
):
    server, _, workspace, access = capture_socket
    access.return_value = granted
    await server.handlers["/frontend"]["frontend:subscribe_workspace"](
        "caller", {"workspace_id": str(workspace.id)}
    )
    server.enter_room.assert_not_awaited()
    server.leave_room.assert_not_awaited()
    assert not realtime._frontend_sid_workspaces["caller"]
