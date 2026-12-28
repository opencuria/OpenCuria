from __future__ import annotations

import asyncio
import uuid
from datetime import timedelta
from unittest.mock import AsyncMock, Mock

import pytest
import socketio
from asgiref.sync import sync_to_async
from django.db import OperationalError
from django.utils import timezone

from apps.accounts.auth_backends import Authentication
from apps.accounts.models import User
from apps.accounts.services.sessions import LoginSessionService
from apps.organizations.models import MembershipRole
from apps.runners.enums import RunnerStatus, TaskStatus, TaskType
from apps.runners.models.inventory import InventorySnapshot
from apps.runners.models.runners import (
    Runner,
    RunnerSystemMetrics,
)
from apps.runners.realtime import frontend_socket, sio_server
from apps.runners.realtime.frontend_socket import _frontend_user_access
from apps.runners.repositories.lifecycle import (
    NewTask,
    OperationRepository,
    TaskRepository,
)
from apps.runners.services.composition import RunnerService
from apps.runners.services.operation_results import RESULT_METHODS
from common.utils import hash_token
from common.workspace_lifecycle import WorkspaceStatus
from common.workspace_sharing import WorkspaceAccess, WorkspaceSharing
from tests.apps.accounts.factories import login_grant
from tests.apps.runners.factories import create_member, create_user, create_workspace


def test_runner_reply_registration() -> None:
    """Lifecycle results require an envelope; active RPC and stream replies remain."""
    sio = socketio.AsyncServer(async_mode="asgi")
    sio_server._register_event_handlers(sio)
    handlers = sio.handlers["/"]
    assert (RESULT_METHODS.keys() - {"workspace:error"}).isdisjoint(handlers)
    assert {
        "harness:exec_chunk",
        "harness:exec_done",
        "workspace:cleanup_unknown_done",
        "workspace:cleanup_unknown_failed",
    }.isdisjoint(handlers)
    assert {
        "operation:result",
        "workspace:error",
        "image:build_progress",
        "harness:exec_wait_result",
        "workspace:stream_output",
    } <= handlers.keys()


@pytest.fixture
def runner_sio(monkeypatch, runner):
    """Exercise registered handlers with real services and committed task records."""
    server = socketio.AsyncServer(async_mode="asgi")
    sio_server._register_event_handlers(server)
    server.emit = AsyncMock()
    server.get_session = AsyncMock(return_value={"runner_id": str(runner.id)})
    service = RunnerService(sio_server=server)
    monkeypatch.setattr("apps.runners.services.composition._root.service", service)
    return server


@pytest.mark.django_db(transaction=True)
@pytest.mark.asyncio
@pytest.mark.parametrize(
    "kind",
    [
        TaskType.START_TERMINAL,
        TaskType.START_DESKTOP,
        TaskType.STOP_DESKTOP,
    ],
)
async def test_direct_rpc_errors_remain_authenticated(
    runner_sio, runner, workspace, kind
):
    task = TaskRepository.create(
        NewTask(
            task_id=uuid.uuid4(), runner=runner, workspace=workspace, task_type=kind
        )
    )
    receive = runner_sio.handlers["/"]["workspace:error"]
    data = {"task_id": str(task.id), "error": "RPC failed"}
    runner_sio.get_session.return_value = {}
    await receive(runner.sid, data)
    runner_sio.get_session.return_value = {"runner_id": str(runner.id)}
    await receive("stale-sid", data)
    task.refresh_from_db()
    assert task.status == TaskStatus.PENDING

    await receive(runner.sid, data)
    task.refresh_from_db()
    assert task.status == TaskStatus.FAILED
    assert task.error == data["error"]
    runner_sio.emit.assert_not_awaited()


@pytest.mark.django_db(transaction=True)
@pytest.mark.asyncio
async def test_lifecycle_completion_requires_bound_result(
    runner_sio, runner, workspace
):
    task = TaskRepository.create(
        NewTask(
            task_id=uuid.uuid4(),
            runner=runner,
            workspace=workspace,
            task_type=TaskType.STOP_WORKSPACE,
        )
    )
    command = task.lifecyclecommand
    data = OperationRepository.envelope(
        command, {**command.payload, "credentials_present": False}
    )
    await runner_sio.handlers["/"]["workspace:error"](
        runner.sid, {"task_id": str(task.id), "error": "Unbound lifecycle error"}
    )
    receive = runner_sio.handlers["/"]["operation:result"]
    for sid, result in [
        ("stale-sid", data),
        (runner.sid, {**data, "attempt": command.attempt + 1}),
    ]:
        await receive(sid, {"event": "workspace:stopped", "data": result})
    task.refresh_from_db()
    workspace.refresh_from_db()
    assert task.status == TaskStatus.PENDING
    assert workspace.status == WorkspaceStatus.RUNNING
    assert workspace.current_task_id == task.id
    runner_sio.emit.assert_not_awaited()

    packet = {"event": "workspace:stopped", "data": data}
    await receive(runner.sid, packet)
    await receive(runner.sid, packet)  # Journal replay stays ACKable.
    task.refresh_from_db()
    workspace.refresh_from_db()
    assert task.status == TaskStatus.COMPLETED
    assert workspace.status == WorkspaceStatus.STOPPED
    assert workspace.credentials_present is False
    assert workspace.current_task_id is None
    assert runner_sio.emit.await_count == 2
    runner_sio.emit.assert_awaited_with(
        "operation:ack",
        {key: data[key] for key in ("operation_id", "attempt", "target", "runner_id")},
        to=runner.sid,
    )


# Async ORM calls use separate connections and need committed fixture data.
@pytest.mark.django_db(transaction=True)
async def test_frontend_workspace_access_follows_the_sharing(workspace, organization):
    owner = create_member(organization, workspace.created_by)
    admin = create_member(organization, role=MembershipRole.ADMIN)
    # Owning a workspace without organization membership grants nothing.
    outsider = create_workspace(runner=workspace.runner, created_by=create_user())
    access_of = _frontend_user_access

    assert await access_of(owner.id, str(workspace.id)) == WorkspaceAccess.OWNER
    assert await access_of(admin.id, str(workspace.id)) is None
    assert await access_of(outsider.created_by_id, str(outsider.id)) is None
    assert await access_of(owner.id, "not-a-uuid") is None
    assert await access_of(owner.id, str(uuid.uuid4())) is None

    workspace.sharing = WorkspaceSharing.USE
    await workspace.asave(update_fields=["sharing"])
    assert await access_of(admin.id, str(workspace.id)) == WorkspaceAccess.USE
    assert await access_of(owner.id, str(workspace.id)) == WorkspaceAccess.OWNER


@pytest.mark.django_db(transaction=True)
@pytest.mark.asyncio
async def test_runner_heartbeat_refreshes_liveness_before_reconciliation(
    runner_sio, runner, monkeypatch
):
    service = sio_server.get_runner_service()
    reconcile = Mock(return_value=[])
    monkeypatch.setattr(service.heartbeat_reconciler, "handle_heartbeat", reconcile)
    vanished = AsyncMock()
    monkeypatch.setattr(
        service.heartbeat_reconciler, "reconcile_vanished_processes", vanished
    )
    Runner.objects.filter(pk=runner.pk).update(
        last_heartbeat_at=timezone.now() - timedelta(hours=1)
    )
    receive = runner_sio.handlers["/"]["runner:heartbeat"]
    workspaces = [{"workspace_id": "w", "status": "running"}]
    tick = {
        "workspaces": workspaces,
        "workspace_states_observed": False,
        "snapshot_complete": False,
        "desktop_epoch": "epoch",
    }

    await receive(runner.sid, tick)
    runner.refresh_from_db()
    assert runner.last_heartbeat_at > timezone.now() - timedelta(seconds=5)
    reconcile.assert_not_called()
    service.session_store.set_runner_epochs(
        str(runner.id), desktop="epoch", process="p"
    )
    assert not service.session_store.knows_desktops(str(runner.id), runner.sid)

    await receive(runner.sid, {**tick, "workspace_states_observed": True})
    assert service.session_store.knows_desktops(str(runner.id), runner.sid)
    assert reconcile.call_args.kwargs["workspaces"] == workspaces
    assert reconcile.call_args.kwargs["runner"].id == runner.id
    vanished.assert_awaited_once()


@pytest.mark.django_db(transaction=True)
@pytest.mark.asyncio
async def test_runner_system_metrics_are_stored_and_old_samples_pruned(
    runner_sio, runner, workspace
):
    """Samples carry server time, one per interval, with only own VM counters."""
    stale = RunnerSystemMetrics.objects.create(
        runner=runner,
        timestamp=timezone.now() - timedelta(hours=25),
        cpu_usage_percent=1.0,
        ram_used_bytes=1,
        ram_total_bytes=1,
        disk_used_bytes=1,
        disk_total_bytes=1,
    )
    receive = runner_sio.handlers["/"]["runner:system_metrics"]
    own = str(workspace.id)
    counters = {
        "ram_used_bytes": 2,
        "ram_total_bytes": 4,
        "disk_used_bytes": 6,
        "disk_total_bytes": 8,
    }
    sample = {
        "timestamp": "2100-01-01T00:00:00Z",
        "cpu_usage_percent": 12.5,
        **counters,
        "vm_metrics": {
            own: {"cpu_usage_percent": 3, **counters, "pad": 1},
            str(uuid.uuid4()): {"cpu_usage_percent": 1, **counters},
            "vm-1": {"cpu_usage_percent": 1, **counters},
        },
    }

    await receive(runner.sid, sample)
    await receive(runner.sid, {**sample, "cpu_usage_percent": 99.0})  # Too fast.

    (reported,) = RunnerSystemMetrics.objects.filter(runner=runner)
    assert reported.id != stale.id
    assert reported.timestamp > timezone.now() - timedelta(seconds=5)
    assert (reported.cpu_usage_percent, reported.ram_total_bytes) == (12.5, 4)
    assert reported.vm_metrics == {own: {"cpu_usage_percent": 3.0, **counters}}

    RunnerSystemMetrics.objects.update(timestamp=timezone.now() - timedelta(minutes=1))
    # Off contract: rejected before anything is stored.
    await receive(runner.sid, {**sample, "vm_metrics": "not-a-dict"})
    await receive(runner.sid, {**sample, "cpu_usage_percent": "1"})

    assert RunnerSystemMetrics.objects.filter(runner=runner).get().id == reported.id


@pytest.mark.django_db(transaction=True)
@pytest.mark.asyncio
async def test_runner_inventory_is_recorded_for_the_current_session_only(
    runner_sio, runner
):
    epoch = str(uuid.uuid4())
    receive = runner_sio.handlers["/"]["runner:inventory"]
    await receive(runner.sid, _inventory(1, epoch))
    await receive("stale-sid", _inventory(2, epoch))
    assert list(
        InventorySnapshot.objects.filter(runner=runner).values_list(
            "session", "sequence"
        )
    ) == [(runner.sid, 1)]


def _inventory(sequence: int, epoch: str, **resource: object) -> dict[str, object]:
    """A runner:inventory scan with one disk (fields of *resource* replaced)."""
    disk = {
        "resource_id": "/disks/a.qcow2",
        "kind": "disk",
        "managed": True,
        "aliases": [],
        "dependencies": [],
        "state": "observed",
        "allocated_bytes": 1,
        "logical_bytes": None,
        "virtual_bytes": 2,
        "shared_bytes": None,
        "reclaimable_bytes": None,
        "provenance": "inspection",
        "metadata": {},
    }
    return {
        "schema_version": 1,
        "inventory_epoch": epoch,
        "inventory_sequence": sequence,
        "complete": True,
        "runtimes": [
            {
                "collected_at": timezone.now().isoformat(),
                "complete": True,
                "errors": [],
                "resources": [disk | resource],
                "filesystems": [],
                "foreign_resource_count": 0,
            }
        ],
    }


@pytest.mark.parametrize(
    "resource",
    [{"managed": "true"}, {"logical_bytes": "1"}, {"aliases": "a"}, {"metadata": []}],
)
@pytest.mark.django_db(transaction=True)
@pytest.mark.asyncio
async def test_a_runtime_scan_off_the_contract_is_refused_on_arrival(
    runner_sio, runner, monkeypatch, resource
):
    recorded: list[object] = []
    monkeypatch.setattr(
        sio_server.StorageService,
        "record_inventory",
        lambda *args: recorded.append(args),
    )
    receive = runner_sio.handlers["/"]["runner:inventory"]
    epoch = str(uuid.uuid4())
    await receive(runner.sid, _inventory(1, epoch, **resource))
    assert recorded == []
    await receive(runner.sid, _inventory(1, epoch))
    assert len(recorded) == 1


@pytest.mark.django_db(transaction=True)
@pytest.mark.asyncio
async def test_operation_heartbeat_marks_only_the_bound_attempt_executing(
    runner_sio, runner, workspace
):
    task = TaskRepository.create(
        NewTask(
            task_id=uuid.uuid4(),
            runner=runner,
            workspace=workspace,
            task_type=TaskType.STOP_WORKSPACE,
        )
    )
    command = task.lifecyclecommand
    phase = command.phase
    data = OperationRepository.envelope(command, command.payload)
    receive = runner_sio.handlers["/"]["operation:heartbeat"]

    await receive(runner.sid, {**data, "attempt": command.attempt + 1})
    await receive("stale-sid", data)
    command.refresh_from_db()
    assert phase != "executing"
    assert (command.phase, command.heartbeat_at) == (phase, None)

    await receive(runner.sid, data)
    command.refresh_from_db()
    assert command.phase == "executing"
    assert command.heartbeat_at is not None
    assert command.heartbeat_at > timezone.now() - timedelta(seconds=5)


@pytest.mark.django_db(transaction=True)
@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("environ", "auth"),
    [
        ({}, None),
        ({}, {}),
        ({}, "runner-secret"),
        ({}, {"token": ""}),
        ({}, {"token": "   "}),
        ({}, {"token": "wrong"}),
        ({"HTTP_AUTHORIZATION": "Bearer "}, None),
        ({"HTTP_AUTHORIZATION": "Bearer    "}, {}),
        ({"HTTP_AUTHORIZATION": "Bearer wrong"}, None),
        ({"HTTP_AUTHORIZATION": "runner-secret"}, None),
        ({"HTTP_AUTHORIZATION": "Basic runner-secret"}, None),
    ],
)
async def test_runner_connect_refuses_missing_or_invalid_tokens(
    runner_sio, runner, environ, auth
):
    Runner.objects.filter(pk=runner.pk).update(
        api_token_hash=hash_token("runner-secret")
    )
    runner_sio.save_session = AsyncMock()

    with pytest.raises(socketio.exceptions.ConnectionRefusedError):
        await runner_sio.handlers["/"]["connect"]("sid-new", environ, auth)

    runner_sio.save_session.assert_not_awaited()
    runner.refresh_from_db()
    assert runner.sid == "test-sid-123"


@pytest.mark.django_db(transaction=True)
@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("environ", "auth"),
    [
        ({"HTTP_AUTHORIZATION": "Bearer runner-secret"}, None),
        ({}, {"token": " runner-secret "}),
        # An empty Bearer header falls back to the auth payload.
        ({"HTTP_AUTHORIZATION": "Bearer "}, {"token": "runner-secret"}),
    ],
)
async def test_runner_connect_binds_the_session_to_the_token_runner(
    runner_sio, runner, environ, auth
):
    Runner.objects.filter(pk=runner.pk).update(
        api_token_hash=hash_token("runner-secret"),
        status=RunnerStatus.OFFLINE,
        sid="",
    )
    runner_sio.save_session = AsyncMock()

    await runner_sio.handlers["/"]["connect"]("sid-new", environ, auth)

    runner_sio.save_session.assert_awaited_once_with(
        "sid-new", {"runner_id": str(runner.id)}
    )
    runner.refresh_from_db()
    assert (runner.status, runner.sid) == (RunnerStatus.ONLINE, "sid-new")


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("step", ["authenticate_runner", "connect_runner"])
async def test_a_database_that_is_away_says_nothing_about_a_token(
    runner_sio, runner, monkeypatch, step
):
    """The runner is asked to try again, not told that it is unknown."""
    Runner.objects.filter(pk=runner.pk).update(
        api_token_hash=hash_token("runner-secret")
    )
    runner_sio.save_session = AsyncMock()
    lifecycle = sio_server.get_runner_service().runner_lifecycle
    monkeypatch.setattr(lifecycle, step, Mock(side_effect=OperationalError("away")))
    environ = {"HTTP_AUTHORIZATION": "Bearer runner-secret"}

    with pytest.raises(
        socketio.exceptions.ConnectionRefusedError, match="not ready"
    ) as refused:
        await runner_sio.handlers["/"]["connect"]("sid-new", environ, None)

    assert "token" not in str(refused.value)
    runner_sio.save_session.assert_not_awaited()


REGISTRATION: dict[str, object] = {
    "status": "ready",
    "inventory_epoch": "process-1",
    "desktop_leases": {"epoch": "lease-epoch"},
}


@pytest.fixture
def announced(monkeypatch) -> list[str]:
    """The runners whose connection changes were told to the other processes."""
    heard: list[str] = []

    async def announce(runner_id: str) -> None:
        heard.append(runner_id)

    monkeypatch.setattr(sio_server, "announce_runner", announce)
    return heard


@pytest.mark.django_db(transaction=True)
@pytest.mark.asyncio
async def test_a_registration_makes_the_session_usable(runner_sio, runner, announced):
    """The runner tells which process it is and what it can do."""
    runner_sio.save_session = AsyncMock()
    capabilities = [
        "requests.replay",
        "streams.resume",
        "streams.resume",
        "x" * 65,
        "from.a.later.release",
    ]
    data = {
        **REGISTRATION,
        "version": "1.2",
        "capabilities": capabilities,
        "update": {"state": "failed", "target": "1.2", "reason": "Broken"},
    }

    await runner_sio.handlers["/"]["runner:register"](runner.sid, data)

    runner.refresh_from_db()
    assert (runner.version, runner.process_epoch) == ("1.2", "process-1")
    known = ["from.a.later.release", "requests.replay", "streams.resume"]
    assert runner.capabilities == known
    assert (runner.update_state, runner.update_target, runner.update_reason) == (
        "failed",
        "1.2",
        "Broken",
    )
    state = sio_server.get_runner_service().session_store.state
    assert state.runner_epochs == {str(runner.id): "lease-epoch"}
    session = {"runner_id": str(runner.id), "resumes": True}
    runner_sio.save_session.assert_awaited_once_with(runner.sid, session)
    assert announced == [str(runner.id)]


@pytest.mark.django_db(transaction=True)
@pytest.mark.asyncio
async def test_a_runner_before_the_first_release_resumes_nothing(
    runner_sio, runner, announced
):
    Runner.objects.filter(pk=runner.pk).update(
        version="1.2",
        capabilities=["requests.replay", "streams.resume"],
        update_state="done",
        update_target="1.2",
    )
    runner_sio.save_session = AsyncMock()

    await runner_sio.handlers["/"]["runner:register"](runner.sid, REGISTRATION)

    runner.refresh_from_db()
    assert (runner.version, runner.capabilities) == ("", [])
    assert (runner.update_state, runner.update_target) == ("", "")
    session = {"runner_id": str(runner.id), "resumes": False}
    runner_sio.save_session.assert_awaited_once_with(runner.sid, session)


@pytest.mark.django_db(transaction=True)
@pytest.mark.asyncio
async def test_a_runner_reports_its_update_and_follows_with_a_heartbeat(
    runner_sio, runner, settings, monkeypatch
):
    settings.OPENCURIA_VERSION = "1.3"
    report = runner_sio.handlers["/"]["runner:update_status"]
    await report(runner.sid, {"state": "switching", "target": "1.2"})
    await report(runner.sid, {"state": "exploding", "target": "1.2"})
    await report("stale-sid", {"state": "failed", "target": "1.2"})
    runner.refresh_from_db()
    assert (runner.update_state, runner.update_target) == ("switching", "1.2")

    Runner.objects.filter(pk=runner.pk).update(
        version="1.2",
        capabilities=["requests.replay", "runner.update", "streams.resume"],
        process_epoch="process-1",
        update_state="done",
        auto_update=True,
    )
    call = AsyncMock(return_value={"ok": True})
    monkeypatch.setattr(
        sio_server.get_runner_service().runner_transport, "call_runner", call
    )
    heartbeat = {
        "workspaces": [],
        "workspace_states_observed": False,
        "snapshot_complete": False,
        "desktop_epoch": "epoch",
    }
    for _ in range(2):
        await runner_sio.handlers["/"]["runner:heartbeat"](runner.sid, heartbeat)
    ((_runner, event, data), _options) = call.await_args_list[0]
    assert (call.await_count, event, data["version"]) == (1, "runner:update", "1.3")


@pytest.mark.django_db(transaction=True)
@pytest.mark.asyncio
async def test_a_registration_off_the_contract_or_of_an_old_session_is_ignored(
    runner_sio, runner, announced
):
    register = runner_sio.handlers["/"]["runner:register"]
    await register(runner.sid, {})
    await register("stale-sid", REGISTRATION)
    runner.refresh_from_db()
    assert runner.process_epoch == ""
    assert announced == []


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("step", ["is_current_runner_session", "register_runner"])
async def test_a_registration_that_fails_ends_the_session(
    runner_sio, runner, announced, monkeypatch, step
):
    """A runner registers once per connection: it has to open another one."""
    runner_sio.disconnect = AsyncMock()
    monkeypatch.setattr(sio_server, "_SESSION_CHECK_SECONDS", 0)
    lifecycle = sio_server.get_runner_service().runner_lifecycle
    monkeypatch.setattr(lifecycle, step, Mock(side_effect=OperationalError("away")))

    await runner_sio.handlers["/"]["runner:register"](runner.sid, REGISTRATION)

    runner_sio.disconnect.assert_awaited_once_with(runner.sid)
    assert announced == []


@pytest.mark.django_db(transaction=True)
async def test_a_database_restart_loses_no_terminal_output(
    runner_sio, runner, monkeypatch
):
    """No runner sends it twice: a check that breaks is made again, in order."""
    lifecycle = sio_server.get_runner_service().runner_lifecycle
    checks = Mock(side_effect=[OperationalError("away"), True, True])
    monkeypatch.setattr(lifecycle, "is_current_runner_session", checks)
    forward = AsyncMock()
    monkeypatch.setattr(
        sio_server.get_runner_service().terminal_sessions,
        "handle_terminal_output",
        forward,
    )
    outputs = [
        {"workspace_id": "w", "terminal_id": "t", "data": "JCA=", "position": position}
        for position in (7, 9)
    ]
    receive = runner_sio.handlers["/"]["terminal:output"]

    await asyncio.gather(*(receive(runner.sid, output) for output in outputs))

    assert [call.args[1] for call in forward.await_args_list] == outputs


@pytest.mark.django_db(transaction=True)
async def test_another_event_that_fails_leaves_the_session_alone(
    runner_sio, runner, monkeypatch
):
    """The runner repeats what matters, and reports regularly anyway."""
    runner_sio.disconnect = AsyncMock()
    monkeypatch.setattr(
        sio_server.get_runner_service().runner_lifecycle,
        "record_runner_heartbeat",
        Mock(side_effect=OperationalError("away")),
    )
    tick = {
        "workspaces": [],
        "workspace_states_observed": False,
        "snapshot_complete": False,
        "desktop_epoch": "epoch",
    }

    await runner_sio.handlers["/"]["runner:heartbeat"](runner.sid, tick)

    runner_sio.disconnect.assert_not_awaited()


@pytest.mark.django_db(transaction=True)
@pytest.mark.asyncio
async def test_only_the_end_of_the_current_session_takes_the_runner_offline(
    runner_sio, runner, announced
):
    """Another API process may hold the runner's next connection already."""
    disconnect = runner_sio.handlers["/"]["disconnect"]
    await disconnect("earlier-sid")
    runner.refresh_from_db()
    assert runner.status == RunnerStatus.ONLINE
    assert announced == []

    await disconnect(runner.sid)
    runner.refresh_from_db()
    assert (runner.status, runner.sid) == (RunnerStatus.OFFLINE, "")
    assert announced == [str(runner.id)]


@pytest.mark.django_db(transaction=True)
@pytest.mark.asyncio
async def test_a_superseded_session_that_still_reports_is_closed(runner_sio, runner):
    """Otherwise a runner that knows no other session would stay unusable."""
    runner_sio.disconnect = AsyncMock()
    tick = {
        "workspaces": [],
        "workspace_states_observed": False,
        "snapshot_complete": False,
        "desktop_epoch": "epoch",
    }
    receive = runner_sio.handlers["/"]["runner:heartbeat"]
    await receive(runner.sid, tick)
    runner_sio.disconnect.assert_not_awaited()
    await receive("superseded", tick)
    runner_sio.disconnect.assert_awaited_once_with("superseded")


@pytest.mark.django_db(transaction=True)
@pytest.mark.asyncio
async def test_frontend_clients_join_their_user_room(monkeypatch):
    """Owner-scoped events reach every client of a user without subscriptions."""
    email = f"sio-room-{uuid.uuid4().hex[:6]}@example.com"
    user = User.objects.create_user(email, email, "secret")
    server = socketio.AsyncServer(async_mode="asgi")
    frontend_socket.register_frontend_handlers(server)
    server.save_session = AsyncMock()
    server.enter_room = AsyncMock()
    authentication = Authentication(user=user, session_id=uuid.uuid4())
    backend = Mock(validate_access_token=Mock(return_value=authentication))
    monkeypatch.setattr("apps.accounts.auth_backends.get_auth_backend", lambda: backend)
    connect = server.handlers["/frontend"]["connect"]

    await connect("sid-1", {}, {"token": "jwt"})
    server.enter_room.assert_awaited_once_with(
        "sid-1", f"user:{user.id}", namespace="/frontend"
    )

    with pytest.raises(socketio.exceptions.ConnectionRefusedError):
        await connect("sid-2", {}, {})
    server.enter_room.assert_awaited_once()
    await server.handlers["/frontend"]["disconnect"]("sid-1")


@pytest.mark.django_db(transaction=True)
@pytest.mark.asyncio
async def test_frontend_clients_disconnect_when_their_session_ends(monkeypatch):
    """Signing out closes the event stream of that session."""
    user = await sync_to_async(create_user)("sio-session")
    ended, kept = [
        uuid.UUID(grant.session.removeprefix("s:"))
        for grant in [await sync_to_async(login_grant)(user) for _ in range(2)]
    ]
    server = socketio.AsyncServer(async_mode="asgi")
    frontend_socket.register_frontend_handlers(server)
    server.save_session = AsyncMock()
    server.enter_room = AsyncMock()
    handlers = server.handlers["/frontend"]
    gone = asyncio.Event()

    async def disconnect(
        sid: str, namespace: str | None = None, ignore_queue: bool = False
    ) -> None:
        # Like the server: the client's handler runs within.
        await handlers["disconnect"](sid)
        assert (sid, namespace) == ("sid-a", "/frontend")
        gone.set()

    server.disconnect = disconnect
    sessions = iter((ended, kept))
    backend = Mock(
        validate_access_token=lambda _token: Authentication(
            user=user, session_id=next(sessions)
        )
    )
    monkeypatch.setattr("apps.accounts.auth_backends.get_auth_backend", lambda: backend)
    monkeypatch.setattr(frontend_socket, "get_runner_service", Mock())

    await handlers["connect"]("sid-a", {}, {"token": "jwt"})
    await handlers["connect"]("sid-b", {}, {"token": "jwt"})
    await sync_to_async(LoginSessionService().end)(user, ended)

    await asyncio.wait_for(gone.wait(), 5)
    await handlers["disconnect"]("sid-b")
    assert frontend_socket._session_watches == {}


@pytest.mark.asyncio
async def test_a_client_that_left_while_it_was_admitted_leaves_nothing(monkeypatch):
    server = socketio.AsyncServer(async_mode="asgi")
    frontend_socket.register_frontend_handlers(server)
    server.save_session = AsyncMock()
    server.enter_room = AsyncMock(side_effect=KeyError("sid-gone"))
    authentication = Authentication(
        user=Mock(id=7, email="left@example.com"), session_id=uuid.uuid4()
    )
    backend = Mock(validate_access_token=Mock(return_value=authentication))
    monkeypatch.setattr("apps.accounts.auth_backends.get_auth_backend", lambda: backend)
    registered = Mock()
    monkeypatch.setattr(frontend_socket, "register_frontend", registered)

    with pytest.raises(socketio.exceptions.ConnectionRefusedError):
        await server.handlers["/frontend"]["connect"]("sid-gone", {}, {"token": "jwt"})

    registered.assert_not_called()
    assert "sid-gone" not in frontend_socket._session_watches
