"""Heartbeat reconciliation of workspace state and idle auto-stop."""

from __future__ import annotations

import uuid
from datetime import timedelta
from unittest.mock import AsyncMock, Mock

import pytest
from django.utils import timezone

from apps.credentials.services.credentials import CredentialSvc
from apps.harness.repositories.sessions import HarnessSessionRepository
from apps.runners.enums import ProcessStatus, TaskType
from apps.runners.models.runners import Runner
from apps.runners.models.workspaces import Task, Workspace, WorkspaceProcess
from apps.runners.repositories.capacity import WorkspaceCapacityRepository
from apps.runners.repositories.lifecycle import NewTask, TaskRepository
from apps.runners.services.composition import RunnerService
from apps.runners.services.domains.heartbeat_reconciler import (
    HeartbeatReconcilerService,
)
from apps.runners.services.workspace_admission import WorkspaceAdmissionService
from common.exceptions import ConflictError
from common.workspace_lifecycle import WorkspaceOperation
from tests.apps.runners.factories import create_workspace

pytestmark = pytest.mark.django_db(transaction=True)


@pytest.fixture
def heartbeat_reconciler(service: RunnerService) -> HeartbeatReconcilerService:
    """The heartbeat reconciler domain of the RunnerService under test."""
    return service.heartbeat_reconciler


@pytest.fixture
def beat(service, heartbeat_reconciler, runner):
    """Send one heartbeat of ``runner``; auto-stop is disabled."""
    heartbeat_reconciler.auto_stop_inactive_workspaces = AsyncMock(return_value=[])

    def beat(workspace=None, observed="running", **report):
        reports = (
            []
            if workspace is None
            else [{"workspace_id": str(workspace.id), "status": observed, **report}]
        )
        return heartbeat_reconciler.handle_heartbeat(runner, reports)

    return beat


def _status(workspace) -> str:
    workspace.refresh_from_db()
    return workspace.status


def _history(workspace, *tasks) -> None:
    """Finished lifecycle history without an owning operation."""
    for task_type, status in tasks:
        Task.objects.create(
            runner=workspace.runner, workspace=workspace, type=task_type, status=status
        )


@pytest.mark.parametrize(
    ("stored", "observed", "expected"),
    [
        ("stopped", "running", "running"),
        ("running", "exited", "stopped"),
        ("running", "stopping", "running"),
        ("stopped", "stopping", "stopped"),
        ("running", "blocked", "running"),
        ("creating", "running", "creating"),
        ("deleting", "running", "deleting"),
    ],
)
def test_runtime_observations_drive_only_settled_states(
    beat, workspace, stored, observed, expected
):
    """Explicit lifecycle transitions are never bypassed by a heartbeat."""
    workspace.status = stored
    workspace.credentials_present = True
    workspace.save()

    beat(workspace, observed)

    assert _status(workspace) == expected
    assert workspace.credentials_present is True


def test_missing_workspaces_keep_their_state(beat, workspace):
    beat()

    assert _status(workspace) == "running"


@pytest.mark.parametrize("stored", ["failed", "deleted", None])
def test_heartbeats_never_ask_the_runner_to_delete_instances(
    beat, sio_mock, runner, user, stored
):
    """Neither unknown nor terminal backend state authorizes runtime cleanup."""
    workspace = (
        create_workspace(runner=runner, created_by=user, status=stored)
        if stored
        else Workspace(id=uuid.uuid4())
    )

    beat(workspace)
    beat(workspace)

    sio_mock.emit.assert_not_awaited()


@pytest.mark.parametrize(
    "change", ["stop_task", "remove_task", "running", "deleting", "failed"]
)
def test_stale_snapshots_cannot_overwrite_newer_lifecycle_state(
    service, beat, runner, workspace, monkeypatch, change
):
    """An owning operation or a newer commit wins over the observation."""
    stale = service.workspaces.get_by_id(workspace.id)
    if change.endswith("_task"):
        task_type = TaskType(f"{change.removesuffix('_task')}_workspace")
        TaskRepository.create(
            NewTask(
                task_id=uuid.uuid4(),
                runner=runner,
                workspace=workspace,
                task_type=task_type,
            )
        )
        expected = "running"
    else:
        Workspace.objects.filter(pk=workspace.id).update(
            status=change, updated_at=stale.updated_at + timedelta(seconds=1)
        )
        expected = change
    monkeypatch.setattr(service.workspaces, "list_by_runner", lambda _runner: [stale])

    beat(workspace, "stopped")

    assert _status(workspace) == expected


@pytest.mark.parametrize("stored", ["running", "failed"])
def test_a_replaced_runner_session_cannot_change_workspaces(
    beat, runner, workspace, stored
):
    _history(workspace, ("create_workspace", "completed"))
    workspace.status = stored
    workspace.save(update_fields=["status"])
    Runner.objects.filter(pk=runner.id).update(sid="replacement-session")

    beat(workspace, "stopped")

    assert _status(workspace) == stored


@pytest.mark.parametrize(
    ("observed", "expected"),
    [("stopped", "stopped"), ("running", "running"), ("paused", "failed")],
)
def test_failed_provisioned_workspaces_follow_usable_observations(
    service, beat, workspace, observed, expected
):
    _history(workspace, ("create_workspace", "completed"), ("stop_workspace", "failed"))
    workspace.status = "failed"
    workspace.save(update_fields=["status"])
    service.frontend_bus.forward_workspace_status = Mock()

    beat(workspace, observed)

    assert _status(workspace) == expected
    if expected != "failed":
        status = service.frontend_bus.forward_workspace_status.call_args.kwargs
        assert status["status"] == expected


@pytest.mark.parametrize(
    "history",
    [
        [],
        [("create_workspace_from_image_instance", "failed")],
        [("create_workspace", "completed"), ("create_workspace", "failed")],
    ],
)
def test_failed_provisioning_is_not_recovered_by_heartbeat(beat, workspace, history):
    _history(workspace, *history)
    workspace.status = "failed"
    workspace.save(update_fields=["status"])

    beat(workspace, "running")

    assert _status(workspace) == "failed"


@pytest.mark.parametrize("observed", ["paused", "crashed", None])
def test_unusable_runtime_fails_the_workspace_but_keeps_its_resources(
    service, beat, runner, workspace, observed
):
    workspace.credentials_present = True
    workspace.save()
    service.session_store.cleanup_desktop_state = Mock()

    assert beat(workspace, observed) == []

    assert _status(workspace) == "failed"
    assert workspace.credentials_present
    with pytest.raises(ConflictError, match="runtime is unavailable"):
        WorkspaceAdmissionService().ensure_interactions_available(workspace.id)
    service.session_store.cleanup_desktop_state.assert_called_once()
    reserved = WorkspaceCapacityRepository.list_reserved_qemu_by_runner(runner.id)
    assert {row.id for row in reserved} == {workspace.id}


def test_credential_failures_do_not_skip_process_and_desktop_reconciliation(
    service, beat, workspace, monkeypatch
):
    process = WorkspaceProcess.objects.create(
        workspace=workspace,
        command="sleep 60",
        name="heartbeat-process",
        pid=1234,
        status=ProcessStatus.RUNNING,
    )
    monkeypatch.setattr(
        CredentialSvc,
        "resolve_workspace_credentials",
        Mock(side_effect=ValueError("invalid credential")),
    )
    service.session_store.sync_desktop_state_from_heartbeat = Mock()

    beat(
        workspace,
        processes=[{"process_id": str(process.id), "status": "exited", "pid": 1234}],
        desktop={"port": 6901, "generation": 1, "epoch": "epoch"},
        desktop_epoch="epoch",
        desktop_generation=1,
        desktop_session_tracked=True,
    )

    process.refresh_from_db()
    assert process.status == ProcessStatus.EXITED
    service.session_store.sync_desktop_state_from_heartbeat.assert_called_once()


def _idle(workspace, timeout=1, idle=timedelta(hours=1)) -> None:
    organization = workspace.runner.organization
    organization.workspace_auto_stop_timeout_minutes = timeout
    organization.save(update_fields=["workspace_auto_stop_timeout_minutes"])
    workspace.last_activity_at = timezone.now() - idle
    workspace.save(update_fields=["last_activity_at"])


async def test_auto_stop_dispatches_a_stop_for_an_idle_workspace(
    service, heartbeat_reconciler, sio_mock, workspace
):
    _idle(workspace)

    tasks = await heartbeat_reconciler.auto_stop_inactive_workspaces(
        runner_id=workspace.runner_id
    )

    assert len(tasks) == 1
    workspace.refresh_from_db()
    assert workspace.active_operation == WorkspaceOperation.STOPPING
    event, payload = sio_mock.emit.await_args.args[:2]
    assert (event, payload["workspace_id"]) == (
        "task:stop_workspace",
        str(workspace.id),
    )


@pytest.mark.parametrize(
    ("auto_stop_minutes", "idle_minutes", "fenced", "stops"),
    [
        (1, 60, False, True),
        (5, 1, False, False),
        (0, 60, False, False),
        (None, 60, False, False),
        (1, 60, True, False),
    ],
)
async def test_auto_stop_policy(
    service,
    heartbeat_reconciler,
    runner,
    workspace,
    auto_stop_minutes,
    idle_minutes,
    fenced,
    stops,
):
    """No or zero timeout disables auto-stop; an intervention fence blocks it."""
    _idle(workspace, auto_stop_minutes, timedelta(minutes=idle_minutes))
    if fenced:
        workspace.current_task = Task.objects.create(
            runner=runner, type="create_image_instance", status="failed"
        )
        workspace.save(update_fields=["current_task"])
    stopped = object()
    service.workspace_lifecycle.stop_workspace = AsyncMock(return_value=stopped)

    result = await heartbeat_reconciler.auto_stop_if_inactive(workspace.id)

    assert result is (stopped if stops else None)
    assert await heartbeat_reconciler.auto_stop_if_inactive(uuid.uuid4()) is None


@pytest.mark.parametrize("when", ["before_scan", "while_claiming"])
async def test_auto_stop_never_stops_a_busy_harness_session(
    service, heartbeat_reconciler, runner, workspace, when
):
    """The busy check is re-read when claiming, not taken from the snapshot."""
    _idle(workspace)
    stale = service.runner_lifecycle.get_workspace(workspace.id)

    def admit_run():
        session = HarnessSessionRepository.create(
            workspace_id=workspace.id, organization_id=runner.organization_id
        )
        HarnessSessionRepository.mark_status(session, "busy")

    stop = service.workspace_lifecycle.stop_workspace
    if when == "before_scan":
        admit_run()
    else:

        async def admit_then_stop(workspace_id, *, auto_stop=False):
            admit_run()
            return await stop(workspace_id, auto_stop=auto_stop)

        service.workspace_lifecycle.stop_workspace = admit_then_stop

    stopped = await heartbeat_reconciler.auto_stop_inactive_workspaces(
        runner_id=runner.id, workspaces=[stale], now=timezone.now()
    )

    assert stopped == []
    assert not Task.objects.filter(workspace=workspace).exists()
    workspace.refresh_from_db()
    assert workspace.active_operation is None
    # Explicit stops do not use the auto-stop harness-session guard.
    task = await stop(workspace.id)
    assert task.workspace_id == workspace.id


async def test_auto_stop_claim_is_released_only_when_no_task_was_created(
    service, sio_mock, workspace, monkeypatch
):
    _idle(workspace)
    monkeypatch.setattr(
        service.tasks, "create", Mock(side_effect=RuntimeError("task store down"))
    )

    with pytest.raises(RuntimeError, match="task store down"):
        await service.workspace_lifecycle.stop_workspace(workspace.id, auto_stop=True)

    workspace.refresh_from_db()
    assert workspace.active_operation is None
    monkeypatch.undo()
    sio_mock.emit.side_effect = RuntimeError("runner unavailable")
    task = await service.workspace_lifecycle.stop_workspace(
        workspace.id, auto_stop=True
    )
    workspace.refresh_from_db()
    assert (workspace.active_operation, workspace.current_task_id) == (
        "stopping",
        task.id,
    )
    assert task.status == "in_progress"
