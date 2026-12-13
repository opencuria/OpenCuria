"""Operator disposition of lifecycle commands and the sanitized runner activity."""

from __future__ import annotations

import uuid

import pytest

from apps.runners.enums import TaskStatus, TaskType
from apps.runners.models.images import ImageDeletionRequest, ImageInstance
from apps.runners.models.workspaces import (
    CaptureRequest,
    LifecycleCommand,
    Task,
    Workspace,
    WorkspaceRecreateRequest,
)
from apps.runners.repositories.disposition import (
    ActivityRepository,
    DispositionRepository,
)
from apps.runners.repositories.lifecycle import NewTask, TaskRepository
from common.workspace_lifecycle import WorkspaceStatus
from tests.apps.runners.factories import create_image, create_org, create_runner

pytestmark = pytest.mark.django_db


def _stop(runner, workspace) -> Task:
    return TaskRepository.create(
        NewTask(runner=runner, workspace=workspace, task_type=TaskType.STOP_WORKSPACE)
    )


def test_operations_are_read_per_organization_or_authenticated_runner(
    runner, workspace, organization
):
    task = _stop(runner, workspace)
    state = DispositionRepository.get(organization.id, task.id)
    assert state is not None
    assert (state.operation_id, state.task_type, state.status) == (
        task.id,
        "stop_workspace",
        "pending",
    )
    assert (state.workspace_owner_id, state.current_task_id, state.retry_count) == (
        workspace.created_by_id,
        task.id,
        0,
    )
    assert DispositionRepository.get(create_org().id, task.id) is None
    assert DispositionRepository.for_runner(str(runner.id), str(task.id)) == state
    other = create_runner(organization)
    assert DispositionRepository.for_runner(str(other.id), str(task.id)) is None
    assert DispositionRepository.for_runner("not-a-uuid", str(task.id)) is None
    assert DispositionRepository.for_runner(str(runner.id), "not-a-uuid") is None


def test_retry_counts_are_read_only_when_numeric(runner, workspace, organization):
    task = _stop(runner, workspace)
    command = LifecycleCommand.objects.get(task=task)
    for stored, expected in ((2, 2), ("2", 0)):
        command.payload = {**command.payload, "_retry_count": stored}
        command.save(update_fields=["payload"])
        state = DispositionRepository.get(organization.id, task.id)
        assert state is not None
        assert state.retry_count == expected


def _locked(organization, task):
    state = DispositionRepository.get(organization.id, task.id)
    assert state is not None
    return DispositionRepository.locked(state)


def test_a_release_disposes_the_command_and_frees_the_workspace(
    runner, workspace, organization
):
    task = _stop(runner, workspace)
    with _locked(organization, task) as disposition:
        assert disposition.workspace() == workspace
        disposition.fail_task("operator gave up")
        disposition.release(
            WorkspaceStatus.STOPPED, credentials_present=False, observed_status="exited"
        )
    command = LifecycleCommand.objects.get(task=task)
    stored = Workspace.objects.get(id=workspace.id)
    assert command.phase == "disposed"
    assert command.payload["_observed_workspace_status"] == "exited"
    assert (stored.current_task_id, stored.active_operation, stored.status) == (
        None,
        None,
        "stopped",
    )
    assert (stored.lifecycle_error, stored.credentials_present) == (
        "operator gave up",
        False,
    )


def test_a_release_without_status_keeps_the_workspace_state(
    runner, workspace, organization
):
    task = _stop(runner, workspace)
    Workspace.objects.filter(id=workspace.id).update(credentials_present=True)
    with _locked(organization, task) as disposition:
        disposition.release(None, credentials_present=None)
    stored = Workspace.objects.get(id=workspace.id)
    assert (stored.status, stored.lifecycle_error, stored.credentials_present) == (
        "running",
        "",
        True,
    )
    assert (
        LifecycleCommand.objects.get(task=task).payload["_observed_workspace_status"]
        == "unknown"
    )


def test_interrupted_children_close_their_reservations(
    runner, user, workspace, organization
):
    task = _stop(runner, workspace)
    capturing = create_image(runner, user, status="capturing", runner_ref="")
    published = create_image(runner, user)
    CaptureRequest.objects.create(
        workspace=workspace, image=capturing, child=task, phase="stop"
    )
    CaptureRequest.objects.create(
        workspace=workspace, image=published, child=task, phase="resume"
    )
    recreate = WorkspaceRecreateRequest.objects.create(
        workspace=workspace, reason="reset", child=task, phase="remove"
    )
    deleting = create_image(runner, user, status="deleting", deleting_task=task)
    with _locked(organization, task) as disposition:
        disposition.fail_task("lost")
        assert disposition.has_recreate_request()
        disposition.interrupt_children("capture interrupted", "reset interrupted")
    assert set(
        CaptureRequest.objects.filter(child=task).values_list(
            "phase", "resume_suppressed", "diagnostic"
        )
    ) == {("failed", True, "capture interrupted")}
    recreate.refresh_from_db()
    assert (recreate.phase, recreate.diagnostic) == ("failed", "reset interrupted")
    statuses = dict(
        ImageInstance.objects.filter(
            id__in=[capturing.id, published.id, deleting.id]
        ).values_list("id", "status")
    )
    assert statuses == {
        capturing.id: "failed",
        published.id: "ready",
        deleting.id: "delete_failed",
    }
    assert ImageInstance.objects.get(id=deleting.id).delete_last_error == "lost"


def test_a_retry_is_a_new_task_that_counts_the_retries(runner, workspace, organization):
    task = _stop(runner, workspace)
    with _locked(organization, task) as disposition:
        assert not disposition.has_recreate_request()
        disposition.fail_task("timed out")
        disposition.release(None)
        retry_id = disposition.create_retry(1)
    retry = Task.objects.get(id=retry_id)
    assert (retry.type, retry.workspace_id, retry.status) == (
        "stop_workspace",
        workspace.id,
        TaskStatus.PENDING,
    )
    payload = LifecycleCommand.objects.get(task=retry).payload
    assert payload["_retry_count"] == 1
    assert Workspace.objects.get(id=workspace.id).current_task_id == retry_id


def test_activity_lists_unfinished_operations_and_workflows_of_one_runner(
    runner, user, workspace, organization
):
    open_task = _stop(runner, workspace)
    done = Task.objects.create(
        runner=runner, workspace=workspace, type="stop_workspace", status="completed"
    )
    LifecycleCommand.objects.create(task=done, deadline_at=done.created_at)
    image = create_image(runner, user)
    CaptureRequest.objects.create(workspace=workspace, image=image, phase="failed")
    WorkspaceRecreateRequest.objects.create(workspace=workspace, reason="update")
    other_runner = create_runner(organization)
    for target_runner in (runner, other_runner):
        ImageDeletionRequest.objects.create(
            organization=organization,
            requested_by=user,
            target_type="image",
            target_id=uuid.uuid4(),
            approval={
                "images": [
                    {"id": "i", "name": "I", "runner_id": str(target_runner.id)}
                ],
                "workspaces": [],
            },
        )
    records = ActivityRepository.records(runner)
    assert [op.task_id for op in records.operations] == [open_task.id]
    assert records.operations[0].workspace_name == workspace.name
    (capture,) = records.capture_requests
    assert (capture.image_name, capture.workspace_name, capture.phase) == (
        image.name,
        workspace.name,
        "failed",
    )
    (recreate,) = records.recreate_requests
    assert recreate.reason == "update"
    assert len(records.deletions) == 1
    assert records.deletions[0]["approval"]["images"][0]["runner_id"] == str(runner.id)
