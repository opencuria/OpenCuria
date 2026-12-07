"""Terminals are bound to the client using them, never left to its goodwill."""

from __future__ import annotations

import uuid
from collections import defaultdict
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
import socketio

from apps.runners.models.runners import Runner
from apps.runners.realtime import frontend_socket
from apps.runners.repositories.lifecycle import NewTask, TaskRepository
from apps.runners.repositories.workspaces import WorkspaceRepository
from apps.runners.services.composition import RunnerService
from apps.runners.services.domains.terminal_sessions import TerminalSessionsService
from apps.runners.services.ports import RunnerRepositories
from common import realtime
from common.workspace_lifecycle import WorkspaceStatus
from tests.apps.runners.support.workflows import mocked_repository

USER = "user-1"
OTHER_USER = "user-2"


@pytest.fixture
def frontends(monkeypatch):
    """Isolate the frontend registry and capture room publications."""
    monkeypatch.setattr(realtime, "_frontend_subscriptions", defaultdict(set))
    monkeypatch.setattr(realtime, "_frontend_sid_workspaces", defaultdict(set))
    monkeypatch.setattr(realtime, "_frontend_users", {})
    server = SimpleNamespace(emit=AsyncMock())
    monkeypatch.setattr(realtime, "get_sio_server", lambda: server)
    return server


@pytest.fixture
def terminals(frontends):
    runner = SimpleNamespace(id=uuid.uuid4(), is_online=True, sid="runner-sid")
    workspace = SimpleNamespace(
        id=uuid.uuid4(),
        status=WorkspaceStatus.RUNNING,
        active_operation="",
        current_task_id=None,
        runner=runner,
    )
    workspaces, task_rows = Mock(), Mock()
    service = RunnerService(
        sio_server=AsyncMock(),
        repositories=RunnerRepositories(
            workspaces=mocked_repository(WorkspaceRepository, workspaces),
            tasks=mocked_repository(TaskRepository, task_rows),
        ),
    )
    workspaces.get_by_id.return_value = workspace
    tasks: dict[uuid.UUID, SimpleNamespace] = {}

    def create_task(new: NewTask) -> SimpleNamespace:
        assert new.workspace is not None
        task = SimpleNamespace(
            id=new.task_id, runner_id=new.runner.id, workspace_id=new.workspace.id
        )
        tasks[task.id] = task
        return task

    task_rows.get_by_id.side_effect = tasks.get
    task_rows.create.side_effect = create_task
    service.runner_transport.emit_to_runner = AsyncMock()
    return service, workspace, frontends


def _connect(sid: str, user_id: str, workspace_id: str | None = None) -> None:
    realtime.register_frontend(sid, user_id)
    if workspace_id is not None:
        realtime.subscribe_frontend(sid, workspace_id)


def _sessions(service: RunnerService) -> TerminalSessionsService:
    """The terminal domain, reached through the composed runner service."""
    return service.terminal_sessions


async def _open(service, workspace, *, client_id=None, user_id=USER, terminal="t1"):
    task = await _sessions(service).start_terminal(
        workspace.id, user_id=user_id, client_id=client_id
    )
    await _sessions(service).handle_terminal_started(
        str(task.id), str(workspace.id), terminal, str(workspace.runner.id)
    )
    return terminal


def _runner_events(service) -> list[tuple[str, dict[str, object]]]:
    return [
        (call.args[1], call.args[2])
        for call in service.runner_transport.emit_to_runner.await_args_list
        if call.args[1] != "task:start_terminal"
    ]


@pytest.mark.asyncio
async def test_disconnect_of_the_requesting_client_closes_its_terminal(terminals):
    service, workspace, _ = terminals
    workspace_id = str(workspace.id)
    _connect("tab-a", USER, workspace_id)
    _connect("tab-b", USER, workspace_id)
    await _open(service, workspace, client_id="tab-a")
    start = service.runner_transport.emit_to_runner.await_args_list[0].args
    # Secrets are already on the workspace disk; a terminal start carries none.
    assert start[1] == "task:start_terminal"
    assert set(start[2]) == {"task_id", "workspace_id", "cols", "rows"}

    await _sessions(service).release_frontend_terminals("tab-b")
    assert _runner_events(service) == []

    await _sessions(service).release_frontend_terminals("tab-a")
    assert _runner_events(service) == [
        ("terminal:close", {"workspace_id": workspace_id, "terminal_id": "t1"})
    ]
    assert service.session_store.state.terminals == {}


@pytest.mark.asyncio
async def test_leaving_a_workspace_releases_only_its_terminals(terminals):
    service, workspace, _ = terminals
    workspace_id = str(workspace.id)
    _connect("tab", USER, workspace_id)
    await _open(service, workspace, client_id="tab")

    await _sessions(service).release_frontend_terminals("tab", str(uuid.uuid4()))
    assert _runner_events(service) == []

    await _sessions(service).release_frontend_terminals("tab", workspace_id)
    assert [event for event, _ in _runner_events(service)] == ["terminal:close"]


@pytest.mark.asyncio
async def test_without_client_id_the_requesters_watching_clients_own_it(terminals):
    service, workspace, _ = terminals
    workspace_id = str(workspace.id)
    _connect("mine", USER, workspace_id)
    _connect("theirs", OTHER_USER, workspace_id)
    await _open(service, workspace)

    route = service.session_store.state.terminals["t1"]
    assert route.owners == {"mine"}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("client_id", "client_user"),
    [("gone", None), ("foreign", OTHER_USER)],
    ids=["disconnected-client", "foreign-client"],
)
async def test_a_terminal_nobody_can_use_is_closed_at_once(
    terminals, client_id, client_user
):
    """A client that left before the PTY started cannot leak it.

    Other tabs of the requester never adopt it, so they do not own it either.
    """
    service, workspace, frontends = terminals
    workspace_id = str(workspace.id)
    _connect("other-tab", USER, workspace_id)
    if client_user:
        _connect(client_id, client_user, workspace_id)

    await _open(service, workspace, client_id=client_id)

    assert _runner_events(service) == [
        ("terminal:close", {"workspace_id": workspace_id, "terminal_id": "t1"})
    ]
    assert service.session_store.state.terminals == {}
    (event, payload), kwargs = frontends.emit.await_args
    assert event == "workspace:error"
    assert payload["workspace_id"] == workspace_id
    assert kwargs["to"] == f"workspace:{workspace_id}"


@pytest.mark.asyncio
async def test_heartbeat_renews_only_attached_terminals_of_that_runner(terminals):
    service, workspace, _ = terminals
    workspace_id = str(workspace.id)
    _connect("tab", USER, workspace_id)
    await _open(service, workspace, client_id="tab", terminal="kept")
    _connect("closing", USER, workspace_id)
    await _open(service, workspace, client_id="closing", terminal="released")
    await _sessions(service).release_frontend_terminals("closing")
    service.runner_transport.emit_to_runner.reset_mock()

    await _sessions(service).renew_terminal_leases(workspace.runner)
    await _sessions(service).renew_terminal_leases(Runner(id=uuid.uuid4()))

    service.runner_transport.emit_to_runner.assert_awaited_once_with(
        workspace.runner,
        "terminal:renew",
        {"terminals": [{"terminal_id": "kept", "workspace_id": workspace_id}]},
    )


@pytest.mark.asyncio
async def test_runner_close_drops_route_and_forwards_reason(terminals):
    service, workspace, frontends = terminals
    workspace_id = str(workspace.id)
    _connect("tab", USER, workspace_id)
    await _open(service, workspace, client_id="tab")

    await _sessions(service).handle_terminal_closed(
        workspace_id, "t1", str(uuid.uuid4()), reason="idle"
    )
    assert "t1" in service.session_store.state.terminals

    await _sessions(service).handle_terminal_closed(
        workspace_id, "t1", str(workspace.runner.id), reason="idle"
    )
    assert service.session_store.state.terminals == {}
    frontends.emit.assert_awaited_with(
        "terminal:closed",
        {"workspace_id": workspace_id, "terminal_id": "t1", "reason": "idle"},
        to=f"workspace:{workspace_id}",
        namespace="/frontend",
    )


@pytest.mark.asyncio
async def test_client_close_stops_renewal_immediately(terminals):
    service, workspace, _ = terminals
    workspace_id = str(workspace.id)
    _connect("tab", USER, workspace_id)
    await _open(service, workspace, client_id="tab")

    await _sessions(service).forward_terminal_close(workspace_id, "t1")
    service.runner_transport.emit_to_runner.reset_mock()
    await _sessions(service).renew_terminal_leases(workspace.runner)

    service.runner_transport.emit_to_runner.assert_not_awaited()


@pytest.mark.asyncio
async def test_offline_runner_does_not_break_release(terminals):
    """The runner's lease expiry closes what the backend cannot reach."""
    service, workspace, _ = terminals
    _connect("tab", USER, str(workspace.id))
    await _open(service, workspace, client_id="tab")
    service.runner_transport.emit_to_runner.side_effect = RuntimeError("offline")

    await _sessions(service).release_frontend_terminals("tab")

    assert service.session_store.state.terminals == {}


@pytest.mark.asyncio
async def test_output_of_unknown_terminals_is_dropped(terminals):
    """Only a routed terminal of that workspace and runner reaches clients."""
    service, workspace, frontends = terminals
    workspace_id = str(workspace.id)
    runner_id = str(workspace.runner.id)
    _connect("tab", USER, workspace_id)
    await _open(service, workspace, client_id="tab")
    frontends.emit.reset_mock()

    sessions = service.terminal_sessions
    await sessions.handle_terminal_output(workspace_id, "unknown", "eA==", runner_id)
    await sessions.handle_terminal_output(
        str(uuid.uuid4()), "t1", "eA==", str(uuid.uuid4())
    )
    await sessions.handle_terminal_closed(str(uuid.uuid4()), "unknown", runner_id)
    frontends.emit.assert_not_awaited()

    await sessions.handle_terminal_output(workspace_id, "t1", "eA==", runner_id)
    assert frontends.emit.await_args.args[0] == "terminal:output"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "forgery", ["unknown-task", "foreign-runner", "other-workspace"]
)
async def test_forged_terminal_started_is_ignored(terminals, forgery):
    """A runner can only announce PTYs for its own start task of that workspace."""
    service, workspace, frontends = terminals
    workspace_id = str(workspace.id)
    _connect("tab", USER, workspace_id)
    task = await _sessions(service).start_terminal(
        workspace.id, user_id=USER, client_id="tab"
    )
    task_id, runner_id = str(task.id), str(workspace.runner.id)
    if forgery == "unknown-task":
        task_id = str(uuid.uuid4())
    elif forgery == "foreign-runner":
        runner_id = str(uuid.uuid4())
    else:
        workspace_id = str(uuid.uuid4())

    await _sessions(service).handle_terminal_started(
        task_id, workspace_id, "t1", runner_id
    )

    assert service.session_store.state.terminals == {}
    assert _runner_events(service) == []
    frontends.emit.assert_not_awaited()
    service.tasks.complete.assert_not_called()


# -- Socket.IO adapter ---------------------------------------------------------


@pytest.mark.asyncio
async def test_socket_disconnect_and_unsubscribe_release_terminals(
    frontends, monkeypatch
):
    server = socketio.AsyncServer(async_mode="asgi")
    frontend_socket.register_frontend_handlers(server)
    server.leave_room = AsyncMock()
    server.get_session = AsyncMock(return_value={"user_id": "123"})
    monkeypatch.setattr(
        frontend_socket,
        "_frontend_user_can_access_workspace",
        AsyncMock(return_value=True),
    )
    service = SimpleNamespace(
        terminal_sessions=SimpleNamespace(release_frontend_terminals=AsyncMock())
    )
    monkeypatch.setattr("apps.runners.services.composition._root.service", service)
    _connect("tab", "123", "workspace")
    handlers = server.handlers["/frontend"]

    await handlers["frontend:unsubscribe_workspace"](
        "tab", {"workspace_id": "workspace"}
    )
    await handlers["disconnect"]("tab")

    releases = service.terminal_sessions.release_frontend_terminals.await_args_list
    assert [call.args for call in releases] == [("tab", "workspace"), ("tab",)]
    assert realtime.frontend_user("tab") is None
