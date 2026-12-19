"""Capture's persisted lifecycle hold fences live workspace interactions."""

from __future__ import annotations

import asyncio
import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from apps.runners.enums import ProcessStatus
from apps.runners.exceptions import RunnerOfflineError, WorkspaceStateError
from apps.runners.realtime import desktop_proxy, desktop_stream
from apps.runners.repositories.lifecycle import TaskRepository
from apps.runners.repositories.workspaces import WorkspaceRepository
from apps.runners.services.composition import RunnerRepositories, RunnerService
from apps.runners.services.domains.process_manager import ProcessLaunch
from apps.runners.services.session_state import TerminalRoute
from common.exceptions import ConflictError
from common.tickets import DESKTOP_TICKETS, EntryGrant
from common.workspace_lifecycle import WorkspaceStatus
from common.workspace_sharing import WorkspaceSharing
from tests.apps.runners.support.workflows import mocked_repository


@pytest.fixture
def interaction_service():
    workspaces = Mock()
    service = RunnerService(
        sio_server=AsyncMock(),
        harness_gateway=Mock(busy_workspace_ids=Mock(return_value=set())),
        repositories=RunnerRepositories(
            workspaces=mocked_repository(WorkspaceRepository, workspaces),
            tasks=mocked_repository(TaskRepository, Mock()),
        ),
    )
    workspace = SimpleNamespace(
        id=uuid.uuid4(),
        status=WorkspaceStatus.RUNNING,
        active_operation="capturing_image",
        current_task_id=uuid.uuid4(),
        sharing=WorkspaceSharing.PRIVATE,
        runner=SimpleNamespace(id=uuid.uuid4(), is_online=True),
    )
    workspaces.get_by_id.return_value = workspace
    # The client "tab" started the terminals the requests below drive.
    for terminal_id in ("terminal", "term"):
        service.terminal_sessions.state.terminals[terminal_id] = TerminalRoute(
            workspace_id=str(workspace.id),
            runner_id=str(workspace.runner.id),
            owners={"tab"},
            user_id="1",
        )
    service.runner_transport.emit_to_runner = AsyncMock()
    service.runner_transport.call_runner = AsyncMock()
    return service, workspace


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("method", "args"),
    [
        ("start_terminal", ()),
        ("start_desktop", ()),
        ("stop_desktop", ()),
        ("write_desktop_clipboard", ("clipboard",)),
        ("read_desktop_clipboard", ()),
        ("forward_terminal_input", ("terminal", "echo danger")),
        ("forward_terminal_resize", ("terminal", 120, 40)),
        ("forward_terminal_close", ("terminal",)),
    ],
)
async def test_capture_blocks_interactive_dispatch(
    interaction_service, method, args, monkeypatch
):
    service, workspace = interaction_service
    workspace_id = str(workspace.id) if method.startswith("forward") else workspace.id
    kwargs: dict[str, object] = {}
    if method in {
        "start_desktop",
        "stop_desktop",
        "write_desktop_clipboard",
        "read_desktop_clipboard",
    }:
        # Supply authenticated ownership without bypassing the real capture guard.
        user = SimpleNamespace(id=uuid.uuid4())
        org_id = uuid.uuid4()
        workspace.created_by_id = user.id
        workspace.organization_id = org_id
        monkeypatch.setattr(
            "apps.organizations.services.organizations.OrganizationService.get_active_membership",
            lambda self, user_id, organization_id: SimpleNamespace(user_id=user_id),
        )
        service.desktop_sessions._viewer_rpc = AsyncMock()
        kwargs = {
            "user": user,
            "organization_id": org_id,
        }
        if method in {"start_desktop", "stop_desktop"}:
            kwargs.update(viewer_client_id=uuid.uuid4(), intent_revision=1)
    elif method.startswith("forward_terminal"):
        kwargs = {"sid": "tab"}
    sessions = (
        service.terminal_sessions if "terminal" in method else service.desktop_sessions
    )
    with pytest.raises(ConflictError):
        await getattr(sessions, method)(workspace_id, *args, **kwargs)
    if "user" in kwargs:
        service.desktop_sessions._viewer_rpc.assert_not_awaited()
    service.runner_transport.emit_to_runner.assert_not_awaited()
    service.runner_transport.call_runner.assert_not_awaited()
    service.tasks.create.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("method", ["forward_files_list", "forward_files_find"])
async def test_capture_blocks_every_file_dispatch(interaction_service, method):
    service, workspace = interaction_service
    request = {"workspace_id": str(workspace.id), "request_id": "r", "query": "q"}
    with pytest.raises(ConflictError):
        await getattr(service.file_transfer, method)(str(workspace.id), request)
    service.runner_transport.emit_to_runner.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "method",
    [
        "start_process",
        "restart_process",
        "stop_process",
        "delete_process",
        "get_process",
        "list_processes",
    ],
)
async def test_capture_blocks_live_processes(interaction_service, method):
    service, workspace = interaction_service
    process = SimpleNamespace(
        id=uuid.uuid4(),
        status=ProcessStatus.RUNNING,
        kind="persistent",
        workspace=workspace,
        pid=123,
    )
    service.process_manager._resolve_process = AsyncMock(return_value=process)
    service.process_rpc.call = AsyncMock()
    target = (
        ProcessLaunch(command="echo danger", name="test")
        if method == "start_process"
        else process.id
    )
    args = (workspace.id,) if method == "list_processes" else (workspace.id, target)
    with pytest.raises(ConflictError):
        await getattr(service.process_manager, method)(*args)
    service.process_rpc.call.assert_not_awaited()
    service.runner_transport.emit_to_runner.assert_not_awaited()


@pytest.mark.asyncio
async def test_saved_process_history_is_allowed(interaction_service):
    service, workspace = interaction_service
    service.processes = Mock()
    service.process_manager.processes = service.processes
    service.processes.list_by_workspace.return_value = []
    assert await service.process_manager.list_processes(workspace.id, live=False) == []


def test_process_guard_preserves_state_and_offline_errors(interaction_service):
    service, workspace = interaction_service
    workspace.status = WorkspaceStatus.DELETING
    with pytest.raises(WorkspaceStateError):
        service.ownership.ensure_process_dispatchable(workspace)
    workspace.status = WorkspaceStatus.STOPPED
    with pytest.raises(WorkspaceStateError):
        service.ownership.ensure_process_dispatchable(workspace)
    workspace.status = WorkspaceStatus.RUNNING
    workspace.active_operation = ""
    workspace.current_task_id = None
    workspace.runner.is_online = False
    with pytest.raises(RunnerOfflineError):
        service.ownership.ensure_process_dispatchable(workspace)


@pytest.mark.asyncio
async def test_normal_terminal_input_dispatches(interaction_service):
    service, workspace = interaction_service
    workspace.active_operation = ""
    workspace.current_task_id = None
    await service.terminal_sessions.forward_terminal_input(
        str(workspace.id), "term", "ok", sid="tab"
    )
    service.runner_transport.emit_to_runner.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("scope_type", ["http", "websocket"])
async def test_new_proxy_requests_blocked_after_auth(monkeypatch, scope_type):
    workspace_id = str(uuid.uuid4())
    cookie = DESKTOP_TICKETS.issue_cookie(
        str(workspace_id), EntryGrant(user_id=1, session="s:viewer")
    )
    access = AsyncMock(return_value=True)
    monkeypatch.setattr(desktop_proxy, "_grant_live", AsyncMock(return_value=True))
    monkeypatch.setattr(desktop_proxy, "_user_can_access_workspace", access)
    monkeypatch.setattr(
        desktop_proxy, "desktop_workspace_available", AsyncMock(return_value=False)
    )
    target = AsyncMock()
    monkeypatch.setattr(desktop_proxy, "_get_desktop_proxy_target", target)
    send = AsyncMock()
    await desktop_proxy.desktop_proxy_app(
        {
            "type": scope_type,
            "path": f"/ws/desktop/{workspace_id}/",
            "query_string": b"",
            "headers": [(b"cookie", f"desktop_auth={cookie}".encode())],
        },
        AsyncMock(),
        send,
    )
    access.assert_awaited_once()
    target.assert_not_awaited()
    first = send.await_args_list[0].args[0]
    assert first.get("status", first.get("code")) == (
        409 if scope_type == "http" else 4009
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("idle", [False, True])
async def test_existing_tunnel_retires_during_capture(monkeypatch, idle):
    sio = AsyncMock()
    monkeypatch.setattr("common.realtime.get_sio_server", lambda: sio)
    monkeypatch.setattr(
        desktop_stream, "desktop_workspace_available", AsyncMock(return_value=False)
    )
    receive = AsyncMock(return_value={"type": "websocket.receive", "bytes": b"input"})
    if idle:

        async def receive() -> desktop_stream.ClientMessage:
            await asyncio.Event().wait()
            raise AssertionError("the browser never sends")

    send = AsyncMock()
    await asyncio.wait_for(
        desktop_stream.ws_proxy_loop(
            receive,
            send,
            desktop_stream.DesktopTunnel(
                tunnel_id="tunnel",
                runner_sid="runner",
                queue=asyncio.Queue(),
                workspace_id=str(uuid.uuid4()),
            ),
        ),
        timeout=1,
    )
    assert all(
        call.args[0] != "desktop:proxy_ws_send" for call in sio.emit.await_args_list
    )
    sio.emit.assert_awaited_once_with(
        "desktop:proxy_ws_close", {"tunnel_id": "tunnel"}, to="runner"
    )
    assert any(
        call.args[0] == {"type": "websocket.close", "code": 4009}
        for call in send.await_args_list
    )


@pytest.mark.django_db(transaction=True)
@pytest.mark.asyncio
async def test_proxy_gate_reads_persisted_capture_hold(workspace):
    workspace.active_operation = "capturing_image"
    workspace.save(update_fields=["active_operation"])
    assert not await desktop_stream.desktop_workspace_available(str(workspace.id))
    workspace.active_operation = ""
    workspace.save(update_fields=["active_operation"])
    assert await desktop_stream.desktop_workspace_available(str(workspace.id))


@pytest.mark.asyncio
async def test_internal_session_cleanup_can_settle_during_capture(interaction_service):
    service, workspace = interaction_service
    row = SimpleNamespace(id=uuid.uuid4())
    service.processes = Mock()
    service.process_manager.processes = service.processes
    service.processes.list_running_session_processes.return_value = [row]
    service.process_state.stop_running = AsyncMock(return_value=row)
    assert await service.process_manager.stop_session_processes(
        workspace.id, uuid.uuid4()
    ) == [row]
    service.process_state.stop_running.assert_awaited_once_with(workspace, row)


@pytest.mark.asyncio
async def test_idle_tunnel_detects_capture_acquired_after_connection(monkeypatch):
    sio = AsyncMock()
    monkeypatch.setattr("common.realtime.get_sio_server", lambda: sio)
    availability = AsyncMock(side_effect=[True, False])
    monkeypatch.setattr(desktop_stream, "desktop_workspace_available", availability)

    async def receive() -> desktop_stream.ClientMessage:
        await asyncio.Event().wait()
        raise AssertionError("the browser never sends")

    send = AsyncMock()
    await asyncio.wait_for(
        desktop_stream.ws_proxy_loop(
            receive,
            send,
            desktop_stream.DesktopTunnel(
                tunnel_id="tunnel",
                runner_sid="runner",
                queue=asyncio.Queue(),
                workspace_id=str(uuid.uuid4()),
            ),
        ),
        timeout=1,
    )
    assert availability.await_count == 2
    send.assert_awaited_once_with({"type": "websocket.close", "code": 4009})
    sio.emit.assert_awaited_once_with(
        "desktop:proxy_ws_close", {"tunnel_id": "tunnel"}, to="runner"
    )


@pytest.mark.asyncio
async def test_file_runner_results_not_blocked_during_capture(
    interaction_service, monkeypatch
):
    service, workspace = interaction_service
    emit = AsyncMock()
    monkeypatch.setattr("common.realtime.emit_to_frontend", emit)
    payload = {
        "workspace_id": str(workspace.id),
        "request_id": "r",
        "path": "/workspace",
        "entries": [],
    }
    await service.file_transfer.handle_files_list_result(payload)
    emit.assert_awaited_once_with("files:list_result", payload, str(workspace.id))


@pytest.mark.asyncio
@pytest.mark.parametrize("online", [True, False])
async def test_file_normal_dispatch_and_offline_error(
    interaction_service, monkeypatch, online
):
    service, workspace = interaction_service
    workspace.active_operation = ""
    workspace.current_task_id = None
    workspace.runner.is_online = online
    emit = AsyncMock()
    monkeypatch.setattr("common.realtime.emit_to_frontend", emit)
    await service.file_transfer.forward_files_list(
        str(workspace.id),
        {"workspace_id": str(workspace.id), "request_id": "list", "path": "/x"},
    )
    if online:
        service.runner_transport.emit_to_runner.assert_awaited_once()
        emit.assert_not_awaited()
    else:
        service.runner_transport.emit_to_runner.assert_not_awaited()
        assert emit.await_args is not None
        assert emit.await_args.args[0] == "files:list_result"
        assert emit.await_args.args[1]["error"] == "Runner is offline"
