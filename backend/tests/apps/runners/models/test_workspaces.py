"""Workspace rows: retained failure fences, diagnostics, guest OS and protected children."""

from __future__ import annotations

import uuid

import pytest
from django.db import IntegrityError, transaction
from django.db.models import ProtectedError

from apps.runners.enums import TaskStatus
from apps.runners.models.workspaces import (
    CaptureRequest,
    LifecycleCommand,
    Task,
    WorkspaceProcess,
    WorkspaceRecreateRequest,
)
from common.guest_os import WINDOWS
from tests.apps.runners.factories import create_image, create_workspace

pytestmark = pytest.mark.django_db

S1, S2 = uuid.uuid4(), uuid.uuid4()


def _fence(workspace, runner, status: str, error: str = "") -> Task:
    task = Task.objects.create(
        runner=runner,
        workspace=workspace,
        type="stop_workspace",
        status=status,
        error=error,
    )
    workspace.current_task = task
    workspace.save(update_fields=["current_task"])
    return task


def test_a_failed_fence_requires_intervention_and_explains_itself(workspace, runner):
    workspace.lifecycle_error = "previous failure"
    assert not workspace.intervention_required
    assert workspace.lifecycle_diagnostic == "previous failure"
    _fence(workspace, runner, TaskStatus.FAILED, "guest did not stop")
    assert workspace.intervention_required
    assert workspace.lifecycle_diagnostic == "guest did not stop"


def test_a_live_fence_is_no_intervention(workspace, runner):
    workspace.lifecycle_error = "older failure"
    _fence(workspace, runner, TaskStatus.IN_PROGRESS)
    assert not workspace.intervention_required
    assert workspace.lifecycle_diagnostic == "older failure"


def test_the_guest_os_comes_from_the_workspace_image(runner, user):
    windows = create_workspace(
        runner=runner,
        created_by=user,
        base_image_instance=create_image(runner, user, guest_os=WINDOWS),
    )
    assert windows.guest_os == WINDOWS
    assert str(windows) == f"Workspace({windows.name}, {windows.status})"


def test_labels_name_rows_without_payloads(workspace, runner):
    task = _fence(workspace, runner, TaskStatus.PENDING)
    assert str(task) == f"Task({str(task.id)[:8]}, stop_workspace, pending)"
    command = LifecycleCommand.objects.create(
        task=task,
        event="task:stop_workspace",
        payload={"secret": "x"},
        deadline_at=task.created_at,
    )
    assert (
        str(command)
        == f"LifecycleCommand({task.id}, task:stop_workspace, {command.phase})"
    )
    assert "secret" not in str(command)


def test_persistent_names_are_unique_and_temps_unique_per_session(workspace):
    WorkspaceProcess.objects.create(
        workspace=workspace, name="web", command="npm start"
    )
    with transaction.atomic(), pytest.raises(IntegrityError):
        WorkspaceProcess.objects.create(workspace=workspace, name="web", command="x")
    temp = WorkspaceProcess.objects.create(
        workspace=workspace, name="web", command="x", kind="temp", session_id=S1
    )
    WorkspaceProcess.objects.create(
        workspace=workspace, name="web", command="x", kind="temp", session_id=S2
    )
    with transaction.atomic(), pytest.raises(IntegrityError):
        WorkspaceProcess.objects.create(
            workspace=workspace, name="web", command="x", kind="temp", session_id=S1
        )
    assert str(temp) == f"WorkspaceProcess({str(temp.id)[:8]}, {temp.status})"


def test_durable_requests_protect_their_workspace_image_and_child(
    workspace, runner, user
):
    image = create_image(runner, user)
    child = Task.objects.create(
        runner=runner, workspace=workspace, type="stop_workspace"
    )
    capture = CaptureRequest.objects.create(
        workspace=workspace, image=image, child=child
    )
    recreate = WorkspaceRecreateRequest.objects.create(
        workspace=workspace, reason="reset", child=child
    )
    assert str(capture) == f"CaptureRequest({workspace.id}, stop)"
    assert str(recreate) == f"WorkspaceRecreateRequest({workspace.id}, reset, remove)"
    for row in (child, image, workspace):
        with transaction.atomic(), pytest.raises(ProtectedError):
            row.delete()


def test_tasks_and_their_commands_go_with_the_workspace(runner, user):
    workspace = create_workspace(runner=runner, created_by=user)
    task = Task.objects.create(
        runner=runner, workspace=workspace, type="stop_workspace"
    )
    LifecycleCommand.objects.create(task=task, deadline_at=task.created_at)
    workspace.delete()
    assert not Task.objects.filter(id=task.id).exists()
    assert not LifecycleCommand.objects.filter(task_id=task.id).exists()
