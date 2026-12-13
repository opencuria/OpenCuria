"""Which workspaces reserve runner capacity, and their latest sizing command."""

from __future__ import annotations

import pytest
from django.utils import timezone

from apps.runners.enums import TaskStatus, TaskType
from apps.runners.models.workspaces import CaptureRequest, LifecycleCommand, Task
from apps.runners.repositories.capacity import WorkspaceCapacityRepository
from common.workspace_lifecycle import WorkspaceOperation, WorkspaceStatus
from tests.apps.runners.factories import create_image, create_runner, create_workspace

pytestmark = pytest.mark.django_db


def _command(workspace, task_type: str, status: str, **payload: object) -> Task:
    task = Task.objects.create(
        runner=workspace.runner, workspace=workspace, type=task_type, status=status
    )
    LifecycleCommand.objects.create(
        task=task, payload=dict(payload), deadline_at=timezone.now()
    )
    return task


def _reserved(runner, **options: bool) -> set[str]:
    rows = WorkspaceCapacityRepository.list_reserved_qemu_by_runner(
        runner.id, **options
    )
    return {row.id.hex for row in rows}


@pytest.fixture
def make(runner, user):
    def make(status: str, **fields: object):
        return create_workspace(runner=runner, created_by=user, status=status, **fields)

    return make


def test_running_and_creating_guests_reserve_but_stopped_and_deleted_do_not(
    runner, user, make
):
    running = make(WorkspaceStatus.RUNNING)
    creating = make(WorkspaceStatus.CREATING)
    stopped = make(WorkspaceStatus.STOPPED)
    deleted = make(WorkspaceStatus.DELETED)
    deleted.current_task = _command(deleted, TaskType.REMOVE_WORKSPACE, "completed")
    deleted.save(update_fields=["current_task"])
    create_workspace(
        runner=create_runner(runner.organization), created_by=user, status="running"
    )
    assert _reserved(runner) == {running.id.hex, creating.id.hex}
    with_disk = _reserved(runner, include_retained_disk=True)
    assert with_disk == {running.id.hex, creating.id.hex, stopped.id.hex}
    assert deleted.id.hex not in with_disk


@pytest.mark.parametrize(
    ("observed", "reserved", "with_disk"),
    [
        (None, True, True),
        ("running", True, True),
        ("stopped", False, True),
        ("exited", False, True),
        ("absent", False, False),
    ],
)
def test_a_failed_guest_reserves_until_proven_released(
    runner, make, observed, reserved, with_disk
):
    failed = make(WorkspaceStatus.FAILED)
    payload = {} if observed is None else {"_observed_workspace_status": observed}
    _command(failed, TaskType.STOP_WORKSPACE, TaskStatus.FAILED, **payload)
    assert (failed.id.hex in _reserved(runner)) is reserved
    assert (failed.id.hex in _reserved(runner, include_retained_disk=True)) is with_disk


def test_open_work_keeps_the_reservation_of_a_released_guest(runner, user, make):
    held = make(WorkspaceStatus.FAILED, active_operation=WorkspaceOperation.RESETTING)
    _command(
        held,
        TaskType.STOP_WORKSPACE,
        TaskStatus.FAILED,
        _observed_workspace_status="absent",
    )
    capturing = make(WorkspaceStatus.STOPPED)
    CaptureRequest.objects.create(
        workspace=capturing, image=create_image(runner, user), phase="capture"
    )
    finished = make(WorkspaceStatus.STOPPED)
    CaptureRequest.objects.create(
        workspace=finished, image=create_image(runner, user), phase="completed"
    )
    assert _reserved(runner) == {held.id.hex, capturing.id.hex}


def test_sizes_and_the_latest_sizing_command_are_reported(runner, make):
    workspace = make(WorkspaceStatus.RUNNING, qemu_vcpus=3, qemu_memory_mb=3072)
    _command(workspace, TaskType.CREATE_WORKSPACE, TaskStatus.COMPLETED, qemu_vcpus=2)
    _command(workspace, TaskType.UPDATE_WORKSPACE, TaskStatus.IN_PROGRESS, qemu_vcpus=4)
    (row,) = WorkspaceCapacityRepository.list_reserved_qemu_by_runner(runner.id)
    assert (row.configured("vcpus"), row.configured("memory_mb")) == (3, 3072)
    assert row.configured("disk_size_gb") == workspace.qemu_disk_size_gb
    assert (row.command_payload, row.command_status) == (
        {"qemu_vcpus": 4},
        "in_progress",
    )


def test_only_updates_or_confirmed_startups_are_sizing_commands(make):
    workspace = make(WorkspaceStatus.RUNNING)
    assert WorkspaceCapacityRepository.last_resource_command(workspace.id) == {}
    _command(workspace, TaskType.RESUME_WORKSPACE, TaskStatus.COMPLETED, qemu_vcpus=2)
    _command(workspace, TaskType.CREATE_WORKSPACE, TaskStatus.FAILED, qemu_vcpus=9)
    _command(workspace, TaskType.STOP_WORKSPACE, TaskStatus.COMPLETED, qemu_vcpus=8)
    assert WorkspaceCapacityRepository.last_resource_command(workspace.id) == {
        "payload": {"qemu_vcpus": 2},
        "task__status": "completed",
    }
