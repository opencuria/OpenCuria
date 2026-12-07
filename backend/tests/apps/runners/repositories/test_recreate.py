"""Durable recreate requests: locks, target images, child tasks and recovery order."""

from __future__ import annotations

import uuid

import pytest
from django.db import transaction

from apps.runners.enums import TaskType
from apps.runners.models.workspaces import (
    LifecycleCommand,
    Workspace,
    WorkspaceRecreateRequest,
)
from apps.runners.repositories.recreate import RecreateRepository
from tests.apps.runners.factories import (
    create_built_image,
    create_image,
    create_runner,
    create_workspace,
)

pytestmark = pytest.mark.django_db


def _request(workspace, phase: str = "remove") -> WorkspaceRecreateRequest:
    request = RecreateRepository.create_request(
        workspace, reason="reset", final_running=True
    )
    request.phase = phase
    RecreateRepository.save_request(request, ["phase"])
    return request


def test_a_new_request_reserves_the_removal_phase(workspace, user):
    request = RecreateRepository.create_request(
        workspace, reason="update", final_running=False, requested_by=user
    )
    stored = WorkspaceRecreateRequest.objects.get(id=request.id)
    assert (stored.phase, stored.reason, stored.final_running) == (
        "remove",
        "update",
        False,
    )
    assert (stored.workspace_id, stored.requested_by_id) == (workspace.id, user.id)


def test_a_child_task_carries_its_command_and_advances_the_request(workspace):
    request = _request(workspace, "stop")
    task = RecreateRepository.create_child(
        request,
        workspace,
        "remove",
        TaskType.REMOVE_WORKSPACE,
        None,
    )
    stored = WorkspaceRecreateRequest.objects.get(id=request.id)
    assert (stored.child_id, stored.phase) == (task.id, "remove")
    command = LifecycleCommand.objects.get(task=task)
    assert command.event == "task:remove_workspace"
    assert Workspace.objects.get(id=workspace.id).current_task_id == task.id
    with RecreateRepository.lock_request(request.id) as locked:
        ws, child, locked_command = RecreateRepository.lock_child(locked)
        assert (ws.id, child.id, locked_command.task_id) == (
            workspace.id,
            task.id,
            task.id,
        )


def test_only_unfinished_requests_are_recovered(runner, user, workspace):
    open_request = _request(workspace, "create")
    for phase in ("completed", "failed"):
        _request(create_workspace(runner=runner, created_by=user), phase)
    assert RecreateRepository.pending_ids() == [open_request.id]
    assert WorkspaceRecreateRequest.objects.get(id=open_request.id).phase == "create"


def test_target_images_are_scoped_to_the_workspace_runner(runner, user):
    image = create_image(runner, user)
    foreign = create_image(create_runner(runner.organization), user)
    with transaction.atomic():
        locked = RecreateRepository.lock_image(runner.id, image.id)
        assert locked is not None
        assert locked.id == image.id
        assert RecreateRepository.lock_image(runner.id, foreign.id) is None
        assert RecreateRepository.lock_image(runner.id, uuid.uuid4()) is None


def test_the_source_line_is_the_pinned_target_before_the_base(runner, user, workspace):
    base_line = RecreateRepository.source_line(workspace)
    assert (base_line.kind, base_line.runner_id) == ("captured", runner.id)
    pinned = create_built_image(runner, user)
    workspace.pending_base_image_instance = pinned
    line = RecreateRepository.source_line(workspace)
    assert (line.kind, line.id) == ("definition", pinned.build_job_id)


def test_workspace_writes_and_refresh(workspace):
    RecreateRepository.update_workspace(workspace.id, {"name": "Updated"})
    assert workspace.name != "Updated"
    RecreateRepository.refresh_workspace(workspace)
    assert workspace.name == "Updated"
    workspace.qemu_disk_size_gb = 42
    RecreateRepository.save_workspace(workspace, ["qemu_disk_size_gb"])
    assert Workspace.objects.get(id=workspace.id).qemu_disk_size_gb == 42
    with RecreateRepository.lock_workspace(workspace.id) as locked:
        assert locked.id == workspace.id
        assert transaction.get_connection().in_atomic_block
