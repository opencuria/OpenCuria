"""Workspace lifecycle commands and the runner results that settle them."""

from __future__ import annotations

import os
import uuid

import pytest
from django.core.exceptions import SynchronousOnlyOperation
from django.utils import timezone

from apps.runners.enums import ProcessStatus, RunnerStatus, TaskStatus, TaskType
from apps.runners.exceptions import RunnerOfflineError
from apps.runners.models.workspaces import Task, Workspace
from apps.runners.repositories.processes import NewProcess
from apps.runners.services.domains.workspace_lifecycle import WorkspaceEdit
from apps.runners.tests.factories import create_env_credential, create_workspace
from common.exceptions import ConflictError
from common.workspace_lifecycle import WorkspaceOperation, WorkspaceStatus

pytestmark = pytest.mark.django_db(transaction=True)


@pytest.mark.parametrize(
    ("connection", "status", "task_status"),
    [
        ("no_session", WorkspaceStatus.DELETING, TaskStatus.IN_PROGRESS),
        ("offline", WorkspaceStatus.PENDING_DELETION, TaskStatus.PENDING),
    ],
)
async def test_removal_stays_queued_for_durable_delivery(
    service, runner, workspace, connection, status, task_status
):
    if connection == "no_session":
        runner.sid = ""
    else:
        runner.status = RunnerStatus.OFFLINE
    runner.save()

    await service.workspace_lifecycle.remove_workspace(workspace.id)

    task = Task.objects.latest("created_at")
    workspace.refresh_from_db()
    assert (task.type, task.status) == (TaskType.REMOVE_WORKSPACE, task_status)
    assert workspace.current_task_id == task.id
    assert workspace.status == status
    assert workspace.delete_requested_at is not None


async def test_running_resize_restarts_and_kills_processes_off_the_event_loop(
    service, workspace, monkeypatch
):
    process = service.processes.create(
        NewProcess(
            process_id=uuid.uuid4(),
            workspace=workspace,
            command="sleep 60",
            workdir="/workspace",
            name="sleeper",
        )
    )
    monkeypatch.delenv("DJANGO_ALLOW_ASYNC_UNSAFE", raising=False)
    try:
        update = await service.workspace_lifecycle.update_workspace(
            workspace.id,
            WorkspaceEdit(resources=(workspace.qemu_vcpus + 1, None, None)),
        )
    except SynchronousOnlyOperation:
        pytest.fail("update_workspace called the ORM from an async context")
    finally:
        os.environ["DJANGO_ALLOW_ASYNC_UNSAFE"] = "true"

    assert update.workspace.active_operation == WorkspaceOperation.RESTARTING
    process.refresh_from_db()
    assert process.status == ProcessStatus.KILLED


async def test_unchanged_resources_do_not_restart(service, sio_mock, runner, workspace):
    update = await service.workspace_lifecycle.update_workspace(
        workspace.id,
        WorkspaceEdit(
            resources=(
                runner.qemu_default_vcpus,
                runner.qemu_default_memory_mb,
                runner.qemu_default_disk_size_gb,
            )
        ),
    )

    assert update.workspace.active_operation is None
    assert not Task.objects.filter(type=TaskType.UPDATE_WORKSPACE).exists()
    sio_mock.emit.assert_not_awaited()


async def test_offline_resize_is_rejected_before_saving(service, offline_runner, user):
    workspace = create_workspace(
        runner=offline_runner, status="running", qemu_vcpus=1, created_by=user
    )

    with pytest.raises(RunnerOfflineError):
        await service.workspace_lifecycle.update_workspace(
            workspace.id, WorkspaceEdit(resources=(2, None, None))
        )

    workspace.refresh_from_db()
    assert workspace.qemu_vcpus == 1


async def test_lifecycle_commands_wait_for_the_active_operation(service, workspace):
    workspace.active_operation = WorkspaceOperation.RESTARTING
    workspace.save(update_fields=["active_operation"])

    with pytest.raises(ConflictError, match="currently restarting"):
        await service.workspace_lifecycle.stop_workspace(workspace.id)


async def test_resume_delivers_the_selected_credentials(
    service, sio_mock, runner, stopped_workspace, user
):
    stopped_workspace.credentials.add(
        create_env_credential(
            runner.organization, user, env_var="GITHUB_TOKEN", value="resume-token"
        )
    )

    await service.workspace_lifecycle.resume_workspace(stopped_workspace.id)

    event, payload = sio_mock.emit.await_args.args[:2]
    assert event == "task:resume_workspace"
    assert payload["env_vars"] == {"GITHUB_TOKEN": "resume-token"}


async def test_terminal_and_file_events_touch_workspace_activity(service, workspace):
    before = workspace.last_activity_at

    await service.terminal_sessions.forward_terminal_input(
        workspace_id=str(workspace.id), terminal_id="term-1", data="ls\n"
    )
    workspace.refresh_from_db()
    after_terminal = workspace.last_activity_at
    await service.file_transfer.forward_files_list(
        str(workspace.id),
        {"workspace_id": str(workspace.id), "request_id": "r", "path": "/"},
    )
    workspace.refresh_from_db()

    assert before <= after_terminal <= workspace.last_activity_at


def test_launch_state_reports_committed_lifecycle_facts(service, workspace, runner):
    """Unattended launches see the intervention fence and a missing workspace."""
    task = Task.objects.create(
        runner=runner, type="create_image_instance", status="failed"
    )
    Workspace.objects.filter(pk=workspace.pk).update(current_task_id=task.id)

    launch_state = service.workspace_lifecycle.get_workspace_launch_state

    assert launch_state(workspace.id) == (
        WorkspaceStatus.RUNNING,
        None,
        RunnerStatus.ONLINE,
        True,
        task.id,
    )
    assert launch_state(uuid.uuid4()) == (None, None, None, False, None)


def _task(workspace, task_type, status=WorkspaceStatus.CREATING, **fields) -> Task:
    Workspace.objects.filter(pk=workspace.pk).update(status=status, **fields)
    return Task.objects.create(
        runner=workspace.runner,
        workspace=workspace,
        type=task_type,
        status=TaskStatus.IN_PROGRESS,
    )


@pytest.mark.parametrize(
    ("ack", "present"), [(None, True), (True, True), (False, False)]
)
def test_created_result_settles_the_workspace_and_its_disk_state(
    service, workspace, ack, present
):
    """Without an acknowledgement the stored credential presence is kept."""
    Workspace.objects.filter(pk=workspace.pk).update(credentials_present=ack is None)
    task = _task(workspace, TaskType.CREATE_WORKSPACE)
    extra = {} if ack is None else {"credentials_present": ack}

    service.workspace_results.handle_workspace_created(
        task_id=str(task.id), workspace_id=str(workspace.id), **extra
    )

    workspace.refresh_from_db()
    task.refresh_from_db()
    assert (workspace.status, workspace.active_operation) == (
        WorkspaceStatus.RUNNING,
        None,
    )
    assert workspace.credentials_present is present
    assert task.status == TaskStatus.COMPLETED


@pytest.mark.parametrize(
    ("task_type", "status", "expected"),
    [
        (
            TaskType.CREATE_WORKSPACE_FROM_IMAGE_INSTANCE,
            WorkspaceStatus.CREATING,
            WorkspaceStatus.FAILED,
        ),
        (
            TaskType.REMOVE_WORKSPACE,
            WorkspaceStatus.DELETING,
            WorkspaceStatus.DELETE_FAILED,
        ),
    ],
)
def test_error_result_fails_the_task_and_the_workspace(
    service, workspace, task_type, status, expected
):
    now = timezone.now()
    task = _task(
        workspace, task_type, status, delete_requested_at=now, delete_started_at=now
    )

    service.workspace_results.handle_workspace_error(
        task_id=str(task.id), error="failed"
    )

    workspace.refresh_from_db()
    task.refresh_from_db()
    assert workspace.status == expected
    assert workspace.active_operation is None
    assert (task.status, task.error) == (TaskStatus.FAILED, "failed")
    if expected == WorkspaceStatus.DELETE_FAILED:
        assert workspace.delete_last_error == "failed"


def test_controlled_stop_records_the_scrubbed_disk(service, workspace):
    task = _task(
        workspace,
        TaskType.STOP_WORKSPACE,
        WorkspaceStatus.RUNNING,
        credentials_present=True,
    )

    service.workspace_results.handle_workspace_stopped(
        str(task.id), str(workspace.id), credentials_present=False
    )

    workspace.refresh_from_db()
    assert workspace.status == WorkspaceStatus.STOPPED
    assert workspace.credentials_present is False
