"""Runner results of workspace lifecycle tasks settle only their open, current task."""

from __future__ import annotations

from unittest.mock import Mock

import pytest
from django.utils import timezone

from apps.runners.enums import TaskStatus, TaskType
from apps.runners.models.workspaces import Task, Workspace
from apps.runners.services.composition import RunnerService
from apps.runners.services.domains.workspace_results import WorkspaceResultService
from common.workspace_lifecycle import WorkspaceOperation, WorkspaceStatus
from tests.apps.runners.factories import create_runner

pytestmark = pytest.mark.django_db(transaction=True)


@pytest.fixture
def workspace_results(service: RunnerService) -> WorkspaceResultService:
    """The workspace results domain of the RunnerService under test."""
    return service.workspace_results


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
    service, workspace_results, workspace, ack, present
):
    """Without an acknowledgement the stored credential presence is kept."""
    Workspace.objects.filter(pk=workspace.pk).update(credentials_present=ack is None)
    task = _task(workspace, TaskType.CREATE_WORKSPACE)
    extra = {} if ack is None else {"credentials_present": ack}

    workspace_results.handle_workspace_created(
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
    service, workspace_results, workspace, task_type, status, expected
):
    now = timezone.now()
    task = _task(
        workspace, task_type, status, delete_requested_at=now, delete_started_at=now
    )

    workspace_results.handle_workspace_error(task_id=str(task.id), error="failed")

    workspace.refresh_from_db()
    task.refresh_from_db()
    assert workspace.status == expected
    assert workspace.active_operation is None
    assert (task.status, task.error) == (TaskStatus.FAILED, "failed")
    if expected == WorkspaceStatus.DELETE_FAILED:
        assert workspace.delete_last_error == "failed"


def test_controlled_stop_records_the_scrubbed_disk(
    service, workspace_results, workspace
):
    task = _task(
        workspace,
        TaskType.STOP_WORKSPACE,
        WorkspaceStatus.RUNNING,
        credentials_present=True,
    )

    workspace_results.handle_workspace_stopped(
        str(task.id), str(workspace.id), credentials_present=False
    )

    workspace.refresh_from_db()
    assert workspace.status == WorkspaceStatus.STOPPED
    assert workspace.credentials_present is False


@pytest.fixture
def bus(service, monkeypatch) -> Mock:
    bus = Mock()
    for name in (
        "forward_workspace_status",
        "forward_workspace_operation",
        "forward_to_frontend",
    ):
        monkeypatch.setattr(service.frontend_bus, name, getattr(bus, name))
    return bus


def _events(bus: Mock) -> list[tuple[str, object]]:
    return [
        (call.args[0], call.args[1].get("status"))
        for call in bus.forward_to_frontend.call_args_list
    ]


@pytest.mark.parametrize(
    "mismatch",
    ["other_runner", "wrong_type", "closed", "superseded", "other_workspace"],
)
def test_results_that_do_not_settle_the_current_open_task_are_ignored(
    service, workspace_results, workspace, stopped_workspace, bus, mismatch
):
    task = _task(workspace, TaskType.STOP_WORKSPACE, WorkspaceStatus.RUNNING)
    target, sender = str(workspace.id), str(workspace.runner_id)
    if mismatch == "other_runner":
        sender = str(create_runner(workspace.runner.organization).id)
    elif mismatch == "wrong_type":
        Task.objects.filter(id=task.id).update(type=TaskType.RESUME_WORKSPACE)
    elif mismatch == "closed":
        Task.objects.filter(id=task.id).update(status=TaskStatus.FAILED)
    elif mismatch == "superseded":
        newer = _task(workspace, TaskType.STOP_WORKSPACE, WorkspaceStatus.RUNNING)
        Workspace.objects.filter(id=workspace.id).update(current_task=newer)
    else:
        target = str(stopped_workspace.id)
    workspace_results.handle_workspace_stopped(str(task.id), target, runner_id=sender)
    workspace.refresh_from_db()
    assert workspace.status == WorkspaceStatus.RUNNING
    bus.forward_workspace_operation.assert_not_called()


def test_a_stop_ends_processes_desktop_and_pending_credential_sync(
    service, workspace_results, workspace, bus
):
    task = _task(workspace, TaskType.STOP_WORKSPACE, WorkspaceStatus.RUNNING)
    key = (str(workspace.runner_id), str(workspace.id))
    service.credential_sync.pending_inject.add(key)
    service.session_store.state.desktops[str(workspace.id)] = {}
    killed = Mock()
    service.process_state.mark_processes_killed = killed
    workspace_results.handle_workspace_stopped(
        str(task.id), str(workspace.id), runner_id=str(workspace.runner_id)
    )
    assert key not in service.credential_sync.pending_inject
    assert not service.session_store.is_desktop_active(str(workspace.id))
    killed.assert_called_once_with(str(workspace.id), reason="workspace_stopped")
    bus.forward_workspace_status.assert_called_once()
    bus.forward_workspace_operation.assert_called_once_with(str(workspace.id), None)


def test_a_resume_runs_the_workspace_and_records_credentials(
    service, workspace_results, workspace, bus
):
    task = _task(
        workspace,
        TaskType.RESUME_WORKSPACE,
        WorkspaceStatus.STOPPED,
        active_operation=WorkspaceOperation.STARTING,
    )
    workspace_results.handle_workspace_resumed(
        str(task.id), str(workspace.id), credentials_present=True
    )
    workspace.refresh_from_db()
    task.refresh_from_db()
    assert (workspace.status, workspace.active_operation) == ("running", None)
    assert workspace.credentials_present is True
    assert task.status == TaskStatus.COMPLETED


def test_an_update_clears_only_the_operation(
    service, workspace_results, workspace, bus
):
    task = _task(
        workspace,
        TaskType.UPDATE_WORKSPACE,
        WorkspaceStatus.RUNNING,
        active_operation=WorkspaceOperation.UPDATING,
    )
    workspace_results.handle_workspace_updated(str(task.id), str(workspace.id))
    workspace.refresh_from_db()
    assert (workspace.status, workspace.active_operation) == ("running", None)
    bus.forward_workspace_status.assert_not_called()


@pytest.mark.parametrize(
    ("observed", "present", "status", "credentials"),
    [
        ("running", True, WorkspaceStatus.RUNNING, True),
        ("exited", False, WorkspaceStatus.STOPPED, False),
        ("unknown", "yes", WorkspaceStatus.CREATING, False),
        (None, None, WorkspaceStatus.CREATING, False),
    ],
)
def test_a_failed_stop_applies_only_known_guest_states(
    service, workspace_results, workspace, bus, observed, present, status, credentials
):
    task = _task(workspace, TaskType.STOP_WORKSPACE, credentials_present=False)
    workspace_results.handle_workspace_error(
        str(task.id),
        "stop failed",
        observed_status=observed,
        credentials_present=present,
    )
    workspace.refresh_from_db()
    assert (workspace.status, workspace.credentials_present) == (status, credentials)
    assert _events(bus)[-1] == ("workspace:error", None)
    assert bus.forward_workspace_status.called is (observed is not None)


def test_rpc_errors_never_fail_lifecycle_tasks(
    service, workspace_results, runner, workspace, bus
):
    lifecycle = _task(workspace, TaskType.STOP_WORKSPACE, WorkspaceStatus.RUNNING)
    terminal = Task.objects.create(
        runner=runner, workspace=workspace, type=TaskType.START_TERMINAL
    )
    workspace_results.handle_workspace_rpc_error(str(lifecycle.id), "boom")
    workspace_results.handle_workspace_rpc_error(str(terminal.id), "boom")
    lifecycle.refresh_from_db()
    terminal.refresh_from_db()
    assert lifecycle.status == TaskStatus.IN_PROGRESS
    assert (terminal.status, terminal.error) == (TaskStatus.FAILED, "boom")


@pytest.mark.parametrize(
    ("result", "status", "event_status"),
    [
        ("deleted", WorkspaceStatus.DELETED, "deleted"),
        ("already_absent", WorkspaceStatus.DELETED, "deleted"),
        ("busy", WorkspaceStatus.DELETE_FAILED, None),
    ],
)
def test_only_a_confirmed_removal_deletes_the_workspace(
    service, workspace_results, workspace, bus, result, status, event_status
):
    task = _task(workspace, TaskType.REMOVE_WORKSPACE, WorkspaceStatus.DELETING)
    workspace_results.handle_workspace_removed(
        str(task.id), str(workspace.id), result=result
    )
    workspace.refresh_from_db()
    task.refresh_from_db()
    assert workspace.status == status
    if event_status is None:
        assert workspace.delete_last_error == "Workspace delete was not confirmed: busy"
        assert task.status == TaskStatus.FAILED
        assert _events(bus) == []
    else:
        assert task.status == TaskStatus.COMPLETED
        assert _events(bus) == [("workspace:status_changed", event_status)]
