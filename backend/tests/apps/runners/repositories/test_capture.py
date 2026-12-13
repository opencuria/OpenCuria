"""Durable capture requests: reserved versions, child tasks and line facts."""

from __future__ import annotations

import uuid

import pytest
from django.db import transaction

from apps.runners.enums import TaskType
from apps.runners.models.images import CapturedImage, ImageInstance
from apps.runners.models.workspaces import (
    CaptureRequest,
    LifecycleCommand,
    Workspace,
    WorkspaceProcess,
)
from apps.runners.repositories.capture import CaptureRepository
from common.guest_os import WINDOWS
from common.workspace_lifecycle import WorkspaceOperation
from tests.apps.runners.factories import create_image, create_org, make_line

pytestmark = pytest.mark.django_db

capture = CaptureRepository


def _request(workspace, phase: str = "stop") -> CaptureRequest:
    line = capture.create_line(workspace, "Snapshot")
    return capture.create_request(
        workspace, line, phase=phase, prior_running=True, message="before upgrade"
    )


def test_a_new_line_belongs_to_the_workspace_owner(workspace, organization):
    line = capture.create_line(workspace, "Snapshot")
    assert (line.organization_id, line.runner_id, line.created_by_id, line.name) == (
        organization.id,
        workspace.runner_id,
        workspace.created_by_id,
        "Snapshot",
    )
    with transaction.atomic():
        assert capture.lock_line(line.id, organization.id) == line
        assert capture.lock_line(line.id, create_org().id) is None


def test_a_reserved_version_snapshots_the_workspace(workspace):
    WorkspaceProcess.objects.create(
        workspace=workspace, name="web", command="npm start", kind="persistent"
    )
    WorkspaceProcess.objects.create(
        workspace=workspace,
        name="tmp",
        command="x",
        kind="temp",
        session_id=uuid.uuid4(),
    )
    request = _request(workspace)
    image = request.image
    assert (request.phase, request.prior_running) == ("stop", True)
    assert (image.status, image.generation, image.message) == (
        "capturing",
        1,
        "before upgrade",
    )
    assert (image.origin_workspace_id, image.min_disk_size_gb, image.guest_os) == (
        workspace.id,
        workspace.qemu_disk_size_gb,
        workspace.guest_os,
    )
    assert image.process_definitions == [
        {"name": "web", "command": "npm start", "workdir": "/workspace"}
    ]


def test_line_facts_follow_its_newest_version(runner, user):
    line, versions = make_line(runner, user, ("ready", "ready"))
    assert capture.line_guest_os(line) == versions[1].guest_os
    empty = CapturedImage.objects.create(
        organization=runner.organization, runner=runner, created_by=user, name="E"
    )
    assert capture.line_guest_os(empty) is None
    assert not capture.version_capturing(line)
    ImageInstance.objects.filter(id=versions[1].id).update(status="capturing")
    assert capture.version_capturing(line)


def test_only_ready_sources_are_available(runner, user):
    ready = create_image(runner, user)
    retired = create_image(runner, user, status="retired")
    assert not capture.image_unavailable(ready.id)
    assert capture.image_unavailable(retired.id)
    assert not capture.image_unavailable(uuid.uuid4())


def test_a_capture_child_names_its_version_and_advances_the_request(workspace):
    request = _request(workspace)
    task = capture.create_child(
        request, workspace, "capture", TaskType.CREATE_IMAGE_INSTANCE
    )
    command = LifecycleCommand.objects.get(task=task)
    assert command.event == "task:create_image_instance"
    assert command.payload["image_instance_id"] == str(request.image_id)
    assert command.payload["name"] == "Snapshot"
    assert ImageInstance.objects.get(id=request.image_id).creating_task_id == task.id
    stored = CaptureRequest.objects.get(id=request.id)
    assert (stored.child_id, stored.phase) == (task.id, "capture")
    with capture.lock_request(request.id) as locked:
        ws, child, locked_command = capture.lock_child(locked)
        assert (ws.id, child.id, locked_command.task_id) == (
            workspace.id,
            task.id,
            task.id,
        )


def test_a_stop_child_carries_no_image(workspace):
    request = _request(workspace, phase="reserved")
    task = capture.create_child(request, workspace, "stop", TaskType.STOP_WORKSPACE)
    command = LifecycleCommand.objects.get(task=task)
    assert "image_instance_id" not in command.payload
    assert ImageInstance.objects.get(id=request.image_id).creating_task_id is None
    assert CaptureRequest.objects.get(id=request.id).phase == "stop"


def test_only_unfinished_requests_are_recovered(workspace, runner, user):
    open_request = _request(workspace)
    for phase in ("completed", "failed"):
        request = _request(workspace)
        request.phase = phase
        capture.save_request(request, ["phase"])
    assert capture.pending_ids() == [open_request.id]


def test_workspace_writes(workspace):
    workspace.active_operation = WorkspaceOperation.CAPTURING_IMAGE
    workspace.repos = ["https://h/a.git"]
    workspace.save(update_fields=["active_operation", "repos"])
    capture.clear_operation(workspace)
    capture.clear_repos(workspace)
    stored = Workspace.objects.get(id=workspace.id)
    assert (stored.active_operation, stored.repos) == (None, [])
    Workspace.objects.filter(id=workspace.id).update(name="Renamed")
    capture.refresh_workspace(workspace)
    assert workspace.name == "Renamed"
    with capture.lock_workspace(workspace.id) as locked:
        assert locked.id == workspace.id


def test_a_failed_version_stays_failed(workspace, runner, user):
    request = _request(workspace)
    capture.fail_image(request.image_id)
    assert capture.image(request.image_id).status == "failed"
    windows = create_image(runner, user, guest_os=WINDOWS)
    with transaction.atomic():
        assert capture.lock_image(windows.id).guest_os == WINDOWS
