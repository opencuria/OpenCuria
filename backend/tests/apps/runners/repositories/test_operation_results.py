"""Locked persistence of runner lifecycle results."""

from __future__ import annotations

import uuid

import pytest

from apps.runners.enums import TaskStatus, TaskType
from apps.runners.models.images import ImageBuildJob, ImageInstance
from apps.runners.models.workspaces import LifecycleCommand, Task, Workspace
from apps.runners.repositories.lifecycle import NewTask, TaskRepository
from apps.runners.repositories.operation_results import OperationResultRepository
from tests.apps.runners.factories import build_version_fields

pytestmark = pytest.mark.django_db


def _stop(runner, workspace) -> Task:
    return TaskRepository.create(
        NewTask(runner=runner, workspace=workspace, task_type=TaskType.STOP_WORKSPACE)
    )


def test_results_without_a_journaled_command_lock_nothing(runner, workspace):
    with OperationResultRepository.locked(str(runner.id), str(uuid.uuid4())) as found:
        assert found is None
    task = TaskRepository.create(
        NewTask(runner=runner, task_type=TaskType.START_DESKTOP)
    )
    LifecycleCommand.objects.filter(task=task).delete()
    with OperationResultRepository.locked(str(runner.id), str(task.id)) as found:
        assert found is None


def test_the_state_reads_identity_journal_and_workspace_fence(runner, workspace):
    task = _stop(runner, workspace)
    with OperationResultRepository.locked(str(runner.id), str(task.id)) as result:
        assert result is not None
        state = result.state()
    command = LifecycleCommand.objects.get(task=task)
    assert (state.task_id, state.runner_id, state.workspace_id) == (
        task.id,
        runner.id,
        workspace.id,
    )
    assert (state.task_type, state.status) == ("stop_workspace", "pending")
    assert (state.phase, state.attempt, state.target) == (
        command.phase,
        command.attempt,
        command.target,
    )
    assert state.current_task_id == task.id


def test_receipt_observations_and_outcome(runner, workspace):
    task = _stop(runner, workspace)
    payload = LifecycleCommand.objects.get(task=task).payload
    with OperationResultRepository.locked(str(runner.id), str(task.id)) as result:
        assert result is not None
        result.mark_received()
        result.record_runtime_observation("stopped")
        Task.objects.filter(id=task.id).update(status="failed", error="disk full")
        assert result.outcome() == ("failed", "disk full")
    command = LifecycleCommand.objects.get(task=task)
    assert command.phase == "result"
    assert command.heartbeat_at is not None
    assert command.payload == {**payload, "_observed_workspace_status": "stopped"}


def test_intervention_fences_and_release_frees_only_this_child(runner, workspace):
    task = _stop(runner, workspace)
    with OperationResultRepository.locked(str(runner.id), str(task.id)) as result:
        assert result is not None
        result.intervene("runner lost the guest")
        result.release_workspace()
    task.refresh_from_db()
    workspace.refresh_from_db()
    assert (task.status, task.error) == ("failed", "runner lost the guest")
    assert LifecycleCommand.objects.get(task=task).phase == "intervention"
    assert workspace.current_task_id is None
    assert workspace.lifecycle_error == "runner lost the guest"


def _failed_build(
    runner, *, current: bool
) -> tuple[Task, ImageBuildJob, ImageInstance]:
    task = TaskRepository.create(NewTask(runner=runner, task_type=TaskType.BUILD_IMAGE))
    fields = build_version_fields(runner)
    job = fields["build_job"]
    assert isinstance(job, ImageBuildJob)
    image = ImageInstance.objects.create(
        **fields, runner=runner, name="v", status="failed", creating_task=task
    )
    job.build_task = task
    job.status = "failed"
    if current:
        job.current_generation = ImageInstance.objects.create(
            **build_version_fields(runner, build_job=job),
            runner=runner,
            name="older",
            status="ready",
        )
    job.save()
    Task.objects.filter(id=task.id).update(status="failed", error="timeout")
    return task, job, image


@pytest.mark.parametrize(
    ("current", "job_status"), [(False, "pending"), (True, "failed")]
)
def test_a_late_result_reopens_its_task_images_and_latest_build(
    runner, current, job_status
):
    task, job, image = _failed_build(runner, current=current)
    deleting = ImageInstance.objects.create(
        **build_version_fields(runner, build_job=job),
        runner=runner,
        name="old",
        status="delete_failed",
        deleting_task=task,
    )
    with OperationResultRepository.locked(str(runner.id), str(task.id)) as result:
        assert result is not None
        result.reopen("building")
    task.refresh_from_db()
    job.refresh_from_db()
    assert (task.status, task.error, task.completed_at) == (
        TaskStatus.IN_PROGRESS,
        "",
        None,
    )
    assert ImageInstance.objects.get(id=image.id).status == "building"
    assert ImageInstance.objects.get(id=deleting.id).status == "deleting"
    assert job.pending_generation_id == image.id
    assert job.status == job_status


def test_reopening_without_the_tasks_image_leaves_the_build_alone(runner):
    task, job, image = _failed_build(runner, current=False)
    ImageInstance.objects.filter(id=image.id).update(creating_task=None)
    with OperationResultRepository.locked(str(runner.id), str(task.id)) as result:
        assert result is not None
        result.reopen("building")
    job.refresh_from_db()
    assert (job.pending_generation_id, job.status) == (None, "failed")
    assert Workspace.objects.count() == 0
