import uuid
from datetime import timedelta
from unittest.mock import AsyncMock, Mock

import pytest
from django.utils import timezone

from apps.credentials.services import CredentialSvc
from apps.harness.sessions.session_repository import HarnessSessionRepository
from apps.runners.enums import ProcessStatus
from apps.runners.models.workspaces import WorkspaceProcess
from apps.runners.services import RunnerService


@pytest.mark.django_db(transaction=True)
def test_credential_resolution_failure_does_not_skip_process_or_desktop_reconcile(
    runner, workspace, monkeypatch
):
    process = WorkspaceProcess.objects.create(
        workspace=workspace,
        command="sleep 60",
        workdir="/workspace",
        name="heartbeat-process",
        pid=1234,
        status=ProcessStatus.RUNNING,
    )
    desktop_sync = Mock()
    monkeypatch.setattr(
        CredentialSvc,
        "resolve_workspace_credentials",
        lambda self, _workspace: (_ for _ in ()).throw(
            ValueError("invalid credential")
        ),
    )
    service = RunnerService()
    service.session_store.sync_desktop_state_from_heartbeat = desktop_sync
    monkeypatch.setattr(
        service.heartbeat_reconciler,
        "auto_stop_inactive_workspaces",
        AsyncMock(return_value=[]),
    )
    desktop = {
        "port": 6901,
        "guest_ip": "10.0.0.1",
        "viewer": True,
        "computer_use": False,
        "mcp": False,
        "holder_count": 1,
        "generation": 1,
        "epoch": "epoch",
    }

    service.heartbeat_reconciler.handle_heartbeat(
        runner,
        [
            {
                "workspace_id": str(workspace.id),
                "status": "running",
                "processes": [
                    {
                        "process_id": str(process.id),
                        "status": "exited",
                        "exit_code": 0,
                        "pid": 1234,
                    }
                ],
                "desktop": desktop,
                "desktop_epoch": "epoch",
                "desktop_generation": 1,
                "desktop_session_tracked": True,
            }
        ],
    )

    process.refresh_from_db()
    assert process.status == ProcessStatus.EXITED
    desktop_sync.assert_called_once_with(
        str(workspace.id),
        desktop,
        runner_id=str(runner.id),
        desktop_epoch="epoch",
        desktop_generation=1,
        desktop_session_tracked=True,
    )


@pytest.mark.django_db(transaction=True)
@pytest.mark.asyncio
async def test_auto_stop_refreshes_busy_harness_state(runner, workspace):
    runner.organization.workspace_auto_stop_timeout_minutes = 1
    runner.organization.save(update_fields=["workspace_auto_stop_timeout_minutes"])
    workspace.last_activity_at = timezone.now() - timedelta(hours=1)
    workspace.save(update_fields=["last_activity_at"])
    service = RunnerService()

    # Snapshot this row before the scheduled run starts, reproducing the
    # heartbeat's pre-admission activity. The fresh service read inside
    # auto-stop must see the busy session and skip the stop.
    stale_workspace = service.runner_lifecycle.get_workspace(workspace.id)
    assert stale_workspace.has_active_harness_session is False
    session = HarnessSessionRepository.create(
        workspace_id=workspace.id,
        organization_id=runner.organization_id,
    )
    HarnessSessionRepository.mark_status(session, "busy")
    service.workspace_lifecycle.stop_workspace = AsyncMock()  # type: ignore[method-assign]

    stopped = await service.heartbeat_reconciler.auto_stop_inactive_workspaces(
        runner_id=runner.id,
        workspaces=[stale_workspace],
        now=timezone.now(),
    )

    assert stopped == []
    service.workspace_lifecycle.stop_workspace.assert_not_awaited()

    # Explicit/manual stops do not use the auto-stop harness-session guard.
    manual_service = RunnerService(sio_server=AsyncMock())
    task = await manual_service.workspace_lifecycle.stop_workspace(workspace.id)
    assert task.workspace_id == workspace.id


@pytest.mark.django_db(transaction=True)
@pytest.mark.asyncio
@pytest.mark.parametrize(
    "timeout,idle_minutes,stops",
    [(1, 60, True), (5, 1, False), (0, 60, False), (None, 60, False)],
)
async def test_auto_stop_if_inactive_applies_the_policy_to_one_workspace(
    runner, workspace, timeout, idle_minutes, stops
):
    """A zero or missing timeout disables auto-stop like the stop claim does."""
    runner.organization.workspace_auto_stop_timeout_minutes = timeout
    runner.organization.save(update_fields=["workspace_auto_stop_timeout_minutes"])
    workspace.last_activity_at = timezone.now() - timedelta(minutes=idle_minutes)
    workspace.save(update_fields=["last_activity_at"])
    service = RunnerService()
    stopped = object()
    service.workspace_lifecycle.stop_workspace = AsyncMock(return_value=stopped)  # type: ignore[method-assign]

    result = await service.heartbeat_reconciler.auto_stop_if_inactive(workspace.id)

    if stops:
        assert result is stopped
        service.workspace_lifecycle.stop_workspace.assert_awaited_once_with(
            workspace.id, auto_stop=True
        )
    else:
        assert result is None
        service.workspace_lifecycle.stop_workspace.assert_not_awaited()
    assert (
        await service.heartbeat_reconciler.auto_stop_if_inactive(uuid.uuid4()) is None
    )


@pytest.mark.django_db(transaction=True)
@pytest.mark.asyncio
async def test_auto_stop_clears_claim_when_task_creation_fails(
    runner, workspace, monkeypatch
):
    runner.organization.workspace_auto_stop_timeout_minutes = 1
    runner.organization.save(update_fields=["workspace_auto_stop_timeout_minutes"])
    workspace.last_activity_at = timezone.now() - timedelta(hours=1)
    workspace.save(update_fields=["last_activity_at"])
    service = RunnerService()
    monkeypatch.setattr(
        service.tasks,
        "create",
        Mock(side_effect=RuntimeError("task store unavailable")),
    )

    with pytest.raises(RuntimeError, match="task store unavailable"):
        await service.workspace_lifecycle.stop_workspace(workspace.id, auto_stop=True)

    workspace.refresh_from_db()
    assert workspace.active_operation is None


@pytest.mark.django_db(transaction=True)
@pytest.mark.asyncio
async def test_auto_stop_releases_claim_when_dispatch_fails(runner, workspace):
    runner.organization.workspace_auto_stop_timeout_minutes = 1
    runner.organization.save(update_fields=["workspace_auto_stop_timeout_minutes"])
    workspace.last_activity_at = timezone.now() - timedelta(hours=1)
    workspace.save(update_fields=["last_activity_at"])
    sio = AsyncMock()
    sio.emit.side_effect = RuntimeError("runner unavailable")
    service = RunnerService(sio_server=sio)

    task = await service.workspace_lifecycle.stop_workspace(
        workspace.id, auto_stop=True
    )
    workspace.refresh_from_db()
    assert workspace.active_operation == "stopping"
    assert workspace.current_task_id == task.id
    assert task.status == "in_progress"


@pytest.mark.django_db(transaction=True)
@pytest.mark.asyncio
async def test_auto_stop_rechecks_busy_session_when_claiming_stop(runner, workspace):
    from apps.runners.models.workspaces import Task

    runner.organization.workspace_auto_stop_timeout_minutes = 1
    runner.organization.save(update_fields=["workspace_auto_stop_timeout_minutes"])
    workspace.last_activity_at = timezone.now() - timedelta(hours=1)
    workspace.save(update_fields=["last_activity_at"])
    service = RunnerService()
    original_stop = service.workspace_lifecycle.stop_workspace

    async def admit_run_then_stop(workspace_id, *, auto_stop=False):
        session = HarnessSessionRepository.create(
            workspace_id=workspace.id,
            organization_id=runner.organization_id,
        )
        HarnessSessionRepository.mark_status(session, "busy")
        return await original_stop(workspace_id, auto_stop=auto_stop)

    service.workspace_lifecycle.stop_workspace = admit_run_then_stop  # type: ignore[method-assign]
    stopped = await service.heartbeat_reconciler.auto_stop_inactive_workspaces(
        runner_id=runner.id,
        now=timezone.now(),
    )

    assert stopped == []
    assert not Task.objects.filter(workspace=workspace).exists()
    workspace.refresh_from_db()
    assert workspace.active_operation is None


@pytest.mark.django_db(transaction=True)
def test_current_session_heartbeat_revives_offline_but_old_session_cannot(runner):
    from apps.runners.models.runners import Runner
    from apps.runners.repositories.runners import RunnerRepository

    runner.sid = "current-session"
    runner.status = "offline"
    runner.last_heartbeat_at = timezone.now() - timedelta(seconds=100)
    runner.save()
    stale = Runner.objects.get(pk=runner.pk)
    RunnerRepository.update_heartbeat(runner)
    runner.refresh_from_db()
    assert runner.status == "online"
    assert runner.sid == "current-session"
    assert runner.last_heartbeat_at > timezone.now() - timedelta(seconds=2)
    runner.sid = "replacement-session"
    runner.status = "offline"
    runner.save()
    RunnerRepository.update_heartbeat(stale)
    runner.refresh_from_db()
    assert runner.status == "offline"
    assert runner.sid == "replacement-session"


@pytest.mark.django_db(transaction=True)
@pytest.mark.asyncio
async def test_offline_current_sid_allowed_only_for_health(runner):
    from asgiref.sync import sync_to_async

    from apps.runners.sio_server import _require_runner_id

    runner.sid = "current-health"
    runner.status = "offline"
    await sync_to_async(runner.save)()
    sio = Mock()
    sio.get_session = AsyncMock(return_value={"runner_id": str(runner.id)})
    assert await _require_runner_id(sio, "current-health", "runner:heartbeat") == str(
        runner.id
    )
    assert await _require_runner_id(sio, "old-session", "runner:heartbeat") is None
    assert await _require_runner_id(sio, "current-health", "runner:inventory") is None


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("task_type", ["stop_workspace", "remove_workspace"])
def test_heartbeat_cannot_change_lifecycle_owned_workspace(
    runner, workspace, task_type
):
    from apps.runners.repositories.lifecycle import TaskRepository

    task = TaskRepository.create(
        task_id=uuid.uuid4(), runner=runner, workspace=workspace, task_type=task_type
    )
    service = RunnerService()
    service.heartbeat_reconciler.auto_stop_inactive_workspaces = AsyncMock(
        return_value=[]
    )
    service.heartbeat_reconciler.handle_heartbeat(
        runner, [{"workspace_id": str(workspace.id), "status": "stopped"}]
    )
    workspace.refresh_from_db()
    assert workspace.status == "running"
    assert workspace.current_task_id == task.id


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("new_status", ["running", "deleting", "deleted", "failed"])
def test_stale_heartbeat_snapshot_cannot_overwrite_newer_lifecycle_state(
    runner, workspace, monkeypatch, new_status
):
    from apps.runners.models.workspaces import Workspace

    service = RunnerService()
    service.heartbeat_reconciler.auto_stop_inactive_workspaces = AsyncMock(
        return_value=[]
    )
    stale = service.workspaces.get_by_id(workspace.id)
    Workspace.objects.filter(pk=workspace.id).update(
        status=new_status, updated_at=stale.updated_at + timedelta(seconds=1)
    )
    monkeypatch.setattr(service.workspaces, "list_by_runner", lambda _runner: [stale])
    service.heartbeat_reconciler.handle_heartbeat(
        runner, [{"workspace_id": str(workspace.id), "status": "stopped"}]
    )
    workspace.refresh_from_db()
    assert workspace.status == new_status


@pytest.mark.django_db(transaction=True)
def test_heartbeat_snapshot_cannot_overwrite_newly_admitted_operation(
    runner, workspace, monkeypatch
):
    from apps.runners.repositories.lifecycle import TaskRepository

    service = RunnerService()
    service.heartbeat_reconciler.auto_stop_inactive_workspaces = AsyncMock(
        return_value=[]
    )
    stale = service.workspaces.get_by_id(workspace.id)
    task = TaskRepository.create(
        task_id=uuid.uuid4(),
        runner=runner,
        workspace=workspace,
        task_type="remove_workspace",
    )
    monkeypatch.setattr(service.workspaces, "list_by_runner", lambda _runner: [stale])
    service.heartbeat_reconciler.handle_heartbeat(
        runner, [{"workspace_id": str(workspace.id), "status": "stopped"}]
    )
    workspace.refresh_from_db()
    assert workspace.status == "running"
    assert workspace.current_task_id == task.id


@pytest.mark.django_db(transaction=True)
def test_replaced_runner_session_cannot_change_workspace_status(runner, workspace):
    from apps.runners.models.runners import Runner

    service = RunnerService()
    service.heartbeat_reconciler.auto_stop_inactive_workspaces = AsyncMock(
        return_value=[]
    )
    Runner.objects.filter(pk=runner.id).update(sid="replacement-session")
    service.heartbeat_reconciler.handle_heartbeat(
        runner, [{"workspace_id": str(workspace.id), "status": "stopped"}]
    )
    workspace.refresh_from_db()
    assert workspace.status == "running"


def _heartbeat_service() -> RunnerService:
    service = RunnerService()
    service.heartbeat_reconciler.auto_stop_inactive_workspaces = AsyncMock(
        return_value=[]
    )
    return service


def _record_task(runner, workspace, task_type: str, status: str) -> None:
    """Record finished lifecycle history without an owning operation."""
    from apps.runners.models.workspaces import Task

    Task.objects.create(
        runner=runner, workspace=workspace, type=task_type, status=status
    )


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("backend_status", ["running", "stopped"])
def test_transitional_stopping_observation_keeps_state_until_stopped(
    runner, workspace, backend_status
):
    workspace.status = backend_status
    workspace.save(update_fields=["status"])
    service = _heartbeat_service()
    report = [{"workspace_id": str(workspace.id), "status": "stopping"}]

    service.heartbeat_reconciler.handle_heartbeat(runner, report)
    workspace.refresh_from_db()
    assert workspace.status == backend_status

    report[0]["status"] = "stopped"
    service.heartbeat_reconciler.handle_heartbeat(runner, report)
    workspace.refresh_from_db()
    assert workspace.status == "stopped"


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(
    "observed,expected",
    [("stopped", "stopped"), ("exited", "stopped"), ("running", "running")],
)
def test_failed_provisioned_workspace_follows_runner_observation(
    runner, workspace, observed, expected
):
    _record_task(runner, workspace, "create_workspace", "completed")
    _record_task(runner, workspace, "stop_workspace", "failed")
    workspace.status = "failed"
    workspace.save(update_fields=["status"])
    service = _heartbeat_service()
    service.frontend_bus.forward_workspace_status = Mock()

    service.heartbeat_reconciler.handle_heartbeat(
        runner, [{"workspace_id": str(workspace.id), "status": observed}]
    )

    workspace.refresh_from_db()
    assert workspace.status == expected
    service.frontend_bus.forward_workspace_status.assert_called_once()
    assert (
        service.frontend_bus.forward_workspace_status.call_args.kwargs["status"]
        == expected
    )


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("observed", ["paused", "stopping", "removed", "unknown"])
def test_failed_provisioned_workspace_stays_failed_without_usable_state(
    runner, workspace, observed
):
    _record_task(runner, workspace, "create_workspace", "completed")
    workspace.status = "failed"
    workspace.save(update_fields=["status"])
    service = _heartbeat_service()

    service.heartbeat_reconciler.handle_heartbeat(
        runner, [{"workspace_id": str(workspace.id), "status": observed}]
    )

    workspace.refresh_from_db()
    assert workspace.status == "failed"


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(
    "history",
    [
        [],
        [("create_workspace", "failed")],
        [("create_workspace_from_image_artifact", "failed")],
        [("create_workspace", "completed"), ("remove_workspace", "failed")],
        [("create_workspace", "completed"), ("create_workspace", "failed")],
    ],
)
@pytest.mark.parametrize("observed", ["running", "stopped"])
def test_failed_provisioning_is_not_recovered_by_heartbeat(
    runner, workspace, history, observed
):
    for task_type, status in history:
        _record_task(runner, workspace, task_type, status)
    workspace.status = "failed"
    workspace.save(update_fields=["status"])
    service = _heartbeat_service()

    service.heartbeat_reconciler.handle_heartbeat(
        runner, [{"workspace_id": str(workspace.id), "status": observed}]
    )

    workspace.refresh_from_db()
    assert workspace.status == "failed"


@pytest.mark.django_db(transaction=True)
def test_failed_workspace_recovery_requires_current_runner_session(runner, workspace):
    from apps.runners.models.runners import Runner

    _record_task(runner, workspace, "create_workspace", "completed")
    workspace.status = "failed"
    workspace.save(update_fields=["status"])
    Runner.objects.filter(pk=runner.id).update(sid="replacement-session")
    service = _heartbeat_service()

    service.heartbeat_reconciler.handle_heartbeat(
        runner, [{"workspace_id": str(workspace.id), "status": "stopped"}]
    )

    workspace.refresh_from_db()
    assert workspace.status == "failed"


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(
    "observed",
    ["paused", "suspended", "unknown", "crashed", "invalid-state", None],
)
def test_unusable_runtime_observation_is_failed_and_keeps_resources(
    runner, workspace, observed
):
    from apps.runners.repositories.workspaces import WorkspaceRepository
    from apps.runners.services.workspace_admission import WorkspaceAdmissionService
    from common.exceptions import ConflictError

    workspace.credentials_present = True
    workspace.save()
    service = RunnerService()
    service.heartbeat_reconciler.auto_stop_inactive_workspaces = AsyncMock(
        return_value=[]
    )
    service.session_store.cleanup_desktop_state = Mock()
    assert (
        service.heartbeat_reconciler.handle_heartbeat(
            runner,
            [{"workspace_id": str(workspace.id), "status": observed}],
        )
        == []
    )
    workspace.refresh_from_db()
    assert workspace.status == "failed" and workspace.credentials_present
    with pytest.raises(ConflictError, match="runtime is unavailable"):
        WorkspaceAdmissionService().ensure_interactions_available(workspace.id)
    service.session_store.cleanup_desktop_state.assert_called_once_with(
        str(workspace.id)
    )
    assert {
        row.id for row in WorkspaceRepository.list_reserved_qemu_by_runner(runner.id)
    } == {workspace.id}


@pytest.mark.django_db(transaction=True)
def test_blocked_runtime_observation_remains_running(runner, workspace):
    service = RunnerService()
    service.heartbeat_reconciler.auto_stop_inactive_workspaces = AsyncMock(
        return_value=[]
    )
    service.session_store.cleanup_desktop_state = Mock()
    service.heartbeat_reconciler.handle_heartbeat(
        runner, [{"workspace_id": str(workspace.id), "status": "blocked"}]
    )
    workspace.refresh_from_db()
    assert workspace.status == "running"
    service.session_store.cleanup_desktop_state.assert_not_called()


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("mode", ["missing", "failed_scan", "owned"])
def test_missing_or_owned_runtime_observation_does_not_override_state(
    runner, workspace, mode
):
    from apps.runners.repositories.lifecycle import TaskRepository

    if mode == "owned":
        TaskRepository.create(
            task_id=uuid.uuid4(),
            runner=runner,
            workspace=workspace,
            task_type="stop_workspace",
        )
    service = RunnerService()
    service.heartbeat_reconciler.auto_stop_inactive_workspaces = AsyncMock(
        return_value=[]
    )
    payload = (
        [{"workspace_id": str(workspace.id), "status": "paused"}]
        if mode == "owned"
        else []
    )
    service.heartbeat_reconciler.handle_heartbeat(runner, payload)
    workspace.refresh_from_db()
    assert workspace.status == "running"
