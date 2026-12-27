"""Workspace lifecycle commands: removal, resize, resume and launch state."""

from __future__ import annotations

import os
import uuid
from unittest.mock import AsyncMock, Mock

import pytest
from django.core.exceptions import SynchronousOnlyOperation
from django.db import OperationalError

from apps.runners.enums import ProcessStatus, RunnerStatus, TaskStatus, TaskType
from apps.runners.exceptions import RunnerOfflineError, WorkspaceOwnerRequiredError
from apps.runners.models.workspaces import Task, Workspace
from apps.runners.repositories.processes import NewProcess
from apps.runners.services.domains.workspace_lifecycle import WorkspaceEdit
from apps.runners.services.recovery import RecoveryService
from common.exceptions import ConflictError
from common.workspace_lifecycle import WorkspaceOperation, WorkspaceStatus
from common.workspace_sharing import WorkspaceSharing
from tests.apps.runners.factories import (
    create_env_credential,
    create_member,
    create_workspace,
    take_away,
)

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


@pytest.mark.parametrize("command", ["stop", "resume", "restart"])
async def test_commands_during_a_restart_of_the_runner_reach_it_afterwards(
    service, sio_mock, runner, workspace, command
):
    """An update of OpenCuria restarts the runners while people work with them."""
    lifecycle = service.workspace_lifecycle
    if command == "resume":
        workspace.status = WorkspaceStatus.STOPPED
        workspace.save(update_fields=["status"])
    take_away(runner)

    if command == "stop":
        await lifecycle.stop_workspace(workspace.id)
    elif command == "resume":
        await lifecycle.resume_workspace(workspace.id)
    else:
        edit = WorkspaceEdit(resources=(3, None, None))
        await lifecycle.update_workspace(workspace.id, edit)
    sio_mock.emit.assert_not_awaited()

    service.runner_lifecycle.connect_runner(runner, sid="after-the-restart")
    transport = AsyncMock()
    await RecoveryService().tick(transport)

    ((event, payload), kwargs) = transport.emit.await_args
    assert (
        event
        == {
            "stop": "task:stop_workspace",
            "resume": "task:resume_workspace",
            "restart": "task:update_workspace",
        }[command]
    )
    assert payload["workspace_id"] == str(workspace.id)
    assert kwargs == {"room": "after-the-restart"}


async def test_a_command_for_a_runner_that_is_gone_is_refused(
    service, runner, stopped_workspace, settings
):
    settings.RUNNER_RECONNECT_GRACE_SECONDS = 300
    take_away(runner, seconds=301)
    with pytest.raises(RunnerOfflineError):
        await service.workspace_lifecycle.resume_workspace(stopped_workspace.id)


async def test_file_events_touch_workspace_activity(service, workspace):
    before = workspace.last_activity_at
    await service.file_transfer.forward_files_list(
        str(workspace.id),
        {"workspace_id": str(workspace.id), "request_id": "r", "path": "/"},
    )
    workspace.refresh_from_db()

    assert before < workspace.last_activity_at


async def test_finished_work_does_not_fail_for_its_activity_record(
    service, workspace, monkeypatch
):
    """The database may be away right after a commit or an editor save."""
    lifecycle = service.workspace_lifecycle
    before = workspace.last_activity_at
    with monkeypatch.context() as away:
        for query in ("get_by_id", "touch_activity"):
            away.setattr(
                lifecycle.workspaces, query, Mock(side_effect=OperationalError("away"))
            )
            await lifecycle.touch_workspace_activity(workspace.id)
            away.undo()
    await lifecycle.touch_workspace_activity(uuid.uuid4())
    workspace.refresh_from_db()
    assert workspace.last_activity_at == before

    await lifecycle.touch_workspace_activity(workspace.id)
    workspace.refresh_from_db()
    assert workspace.last_activity_at > before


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
        True,
        True,
        task.id,
    )
    assert launch_state(uuid.uuid4()) == (None, None, False, False, None)


def test_a_launch_waits_for_a_runner_that_is_away_for_a_moment(
    service, workspace, runner, settings
):
    settings.RUNNER_RECONNECT_GRACE_SECONDS = 300
    launch_state = service.workspace_lifecycle.get_workspace_launch_state
    take_away(runner, seconds=299)
    assert launch_state(workspace.id).runner_available
    take_away(runner, seconds=301)
    assert not launch_state(workspace.id).runner_available


@pytest.fixture
def announce(service, monkeypatch) -> AsyncMock:
    """Applying a committed sharing change to live clients."""
    announce = AsyncMock()
    monkeypatch.setattr(
        service.workspace_lifecycle.frontend_bus, "announce_sharing", announce
    )
    return announce


async def test_a_sharing_change_is_stored_then_announced(
    service, workspace, user, announce
):
    update = await service.workspace_lifecycle.update_workspace(
        workspace.id, WorkspaceEdit(sharing=WorkspaceSharing.MANAGE), user=user
    )

    assert update.workspace.sharing == WorkspaceSharing.MANAGE
    [(announced, previous)] = [call.args for call in announce.await_args_list]
    assert (announced.id, announced.sharing, previous) == (
        workspace.id,
        WorkspaceSharing.MANAGE,
        WorkspaceSharing.PRIVATE,
    )


async def test_an_unchanged_sharing_is_not_announced(
    service, workspace, user, announce
):
    await service.workspace_lifecycle.update_workspace(
        workspace.id, WorkspaceEdit(sharing=WorkspaceSharing.PRIVATE), user=user
    )
    await service.workspace_lifecycle.update_workspace(
        workspace.id, WorkspaceEdit(name="Renamed"), user=user
    )

    announce.assert_not_awaited()


@pytest.mark.parametrize(
    "edit",
    [
        WorkspaceEdit(sharing=WorkspaceSharing.PRIVATE),
        WorkspaceEdit(credential_ids=[]),
        WorkspaceEdit(plugin_ids=[]),
    ],
    ids=["sharing", "credentials", "plugins"],
)
async def test_members_never_make_owner_only_edits(service, workspace, announce, edit):
    workspace.sharing = WorkspaceSharing.MANAGE
    await workspace.asave(update_fields=["sharing"])
    manager = create_member(workspace.organization)

    with pytest.raises(WorkspaceOwnerRequiredError):
        await service.workspace_lifecycle.update_workspace(
            workspace.id, edit, user=manager
        )

    await workspace.arefresh_from_db()
    assert workspace.sharing == WorkspaceSharing.MANAGE
    announce.assert_not_awaited()
