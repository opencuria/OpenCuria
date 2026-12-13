"""Image builds, capture admission and runner deletion results."""

from __future__ import annotations

import pytest
from django.utils import timezone

from apps.runners.enums import TaskStatus, TaskType
from apps.runners.exceptions import WorkspaceNotFoundError
from apps.runners.models.images import ImageBuildJob, ImageDefinition, ImageInstance
from apps.runners.models.workspaces import LifecycleCommand, Task
from apps.runners.services.composition import RunnerService
from apps.runners.services.domains.image_lifecycle import ImageLifecycleService
from common.exceptions import ConflictError
from common.workspace_lifecycle import WorkspaceStatus
from tests.apps.runners.factories import (
    build_version_fields,
    create_built_image,
    create_org,
    create_runner,
    create_workspace,
)
from tests.apps.runners.support.workflows import required

pytestmark = pytest.mark.django_db(transaction=True)


@pytest.fixture
def image_lifecycle(service: RunnerService) -> ImageLifecycleService:
    """The image lifecycle domain of the RunnerService under test."""
    return service.image_lifecycle


def _recipe(runner, user, **fields) -> ImageDefinition:
    return ImageDefinition.objects.create(
        organization=runner.organization,
        created_by=user,
        name=fields.pop("name", "Recipe"),
        base_distro="ubuntu:24.04",
        **fields,
    )


async def test_activating_a_built_job_reuses_its_image(
    service, image_lifecycle, sio_mock, runner, user
):
    image = create_built_image(
        runner,
        user,
        build_status=ImageBuildJob.Status.DEACTIVATED,
        status=ImageInstance.Status.RETIRED,
    )
    build = required(image.build_job)
    ImageBuildJob.objects.filter(pk=build.pk).update(built_at=timezone.now())
    build.refresh_from_db()

    updated = await image_lifecycle.activate_build_job(build, created_by=user)

    image.refresh_from_db()
    assert updated.status == ImageBuildJob.Status.ACTIVE
    assert image.status == ImageInstance.Status.READY
    sio_mock.emit.assert_not_called()


async def test_activating_a_never_built_job_starts_a_build(
    service, image_lifecycle, sio_mock, runner, user
):
    build = ImageBuildJob.objects.create(
        image_definition=_recipe(runner, user),
        runner=runner,
        status=ImageBuildJob.Status.DEACTIVATED,
    )

    await image_lifecycle.activate_build_job(build, created_by=user)

    build.refresh_from_db()
    assert build.status == ImageBuildJob.Status.PENDING
    sio_mock.emit.assert_called()


async def test_builds_for_offline_runners_stay_pending(
    service, image_lifecycle, sio_mock, offline_runner, user
):
    build = await image_lifecycle.trigger_build_job(
        image_definition=_recipe(offline_runner, user),
        runner=offline_runner,
        activate=True,
        created_by=user,
    )

    assert build.status == ImageBuildJob.Status.PENDING
    assert build.build_task_id
    assert build.pending_generation_id
    sio_mock.emit.assert_not_called()


async def test_deleting_recipes_cannot_be_built_but_failed_deletions_restore(
    service, image_lifecycle, runner, user
):
    deleting = _recipe(runner, user, status=ImageDefinition.Status.DELETING)
    with pytest.raises(ConflictError, match="deleting"):
        await image_lifecycle.trigger_build_job(
            image_definition=deleting, runner=runner, activate=True
        )
    failed = _recipe(
        runner,
        user,
        name="Failed",
        status=ImageDefinition.Status.DELETE_FAILED,
        delete_last_error="still used by 1 workspace(s)",
    )

    await image_lifecycle.activate_image_definition(failed.id)

    failed.refresh_from_db()
    assert (failed.status, failed.is_active) == (ImageDefinition.Status.ACTIVE, True)
    assert failed.delete_last_error == ""


def test_build_progress_appends_a_capped_log_tail_from_the_bound_runner(
    service, image_lifecycle, runner, user
):
    from apps.runners.repositories.image_generations import ImageGenerationRepository

    build, _, task = ImageGenerationRepository.request(
        definition=_recipe(runner, user), runner=runner, rendered_input={}
    )
    lifecycle = image_lifecycle
    ImageBuildJob.objects.filter(id=build.id).update(build_log="old\n")

    lifecycle.handle_image_build_progress(
        str(build.id), "new line", runner_id=str(runner.id), task_id=str(task.id)
    )
    build.refresh_from_db()
    assert (build.status, build.build_log) == ("pending", "old\nnew line\n")

    big = "y" * (lifecycle.BUILD_LOG_MAX_CHARS + 100)
    ImageBuildJob.objects.filter(id=build.id).update(build_log=big)
    lifecycle.handle_image_build_progress(
        str(build.id), "tail", runner_id=None, task_id=str(task.id)
    )
    build.refresh_from_db()
    assert len(build.build_log) == lifecycle.BUILD_LOG_MAX_CHARS
    assert build.build_log.endswith("tail\n")

    lifecycle.handle_image_build_progress(
        str(build.id), "evil", runner_id=str(create_runner().id)
    )
    assert ImageBuildJob.objects.get(id=build.id).build_log == build.build_log


def test_retired_recipes_cannot_be_reactivated(runner, user):
    definition = _recipe(runner, user, status="pending_deletion")

    with pytest.raises(ConflictError):
        definition.is_active = True


def test_runner_deletion_results_settle_images_builds_and_recipes(
    service, image_lifecycle, runner, user
):
    task = Task.objects.create(
        runner=runner, type=TaskType.DELETE_IMAGE, status=TaskStatus.IN_PROGRESS
    )
    deleted = ImageInstance.objects.create(
        **build_version_fields(runner),
        runner=runner,
        name="Delete Confirmed",
        runner_ref="deleted:1",
        status=ImageInstance.Status.DELETING,
        deleting_task_id=str(task.id),
    )
    image_lifecycle.handle_image_instance_deleted(
        task_id=str(task.id),
        image_instance_id=str(deleted.id),
        runner_id=str(runner.id),
    )
    deleted.refresh_from_db()
    task.refresh_from_db()
    assert deleted.status == ImageInstance.Status.DELETED
    assert task.status == TaskStatus.COMPLETED

    failing = Task.objects.create(
        runner=runner, type=TaskType.DELETE_IMAGE, status=TaskStatus.IN_PROGRESS
    )
    definition = _recipe(runner, user, status=ImageDefinition.Status.DELETING)
    image = create_built_image(
        runner,
        user,
        definition=definition,
        build_status=ImageBuildJob.Status.DELETING,
        status=ImageInstance.Status.DELETING,
        deleting_task_id=str(failing.id),
    )
    ImageBuildJob.objects.filter(pk=image.build_job_id).update(deleting_task=failing)

    image_lifecycle.handle_image_instance_delete_failed(
        task_id=str(failing.id), error="runner refused", runner_id=str(runner.id)
    )

    image.refresh_from_db()
    definition.refresh_from_db()
    failing.refresh_from_db()
    assert image.status == ImageInstance.Status.DELETE_FAILED
    assert required(image.build_job).status == ImageBuildJob.Status.DELETE_FAILED
    assert definition.status == ImageDefinition.Status.DELETE_FAILED
    assert "runner refused" in definition.delete_last_error
    assert failing.status == TaskStatus.FAILED


@pytest.mark.parametrize("credentials_present", [False, True])
async def test_capture_needs_a_scrubbed_disk(
    service, image_lifecycle, sio_mock, runner, user, credentials_present
):
    workspace = create_workspace(
        runner=runner,
        status=WorkspaceStatus.STOPPED,
        created_by=user,
        credentials_present=credentials_present,
    )

    if credentials_present:
        with pytest.raises(ConflictError, match="credentials on disk"):
            await image_lifecycle.create_image_instance(
                workspace_id=workspace.id, name="capture"
            )
        return
    captured, task = await image_lifecycle.create_image_instance(
        workspace_id=workspace.id, name="capture"
    )

    assert (captured.id, task.type) == (workspace.id, TaskType.CREATE_IMAGE_INSTANCE)
    assert LifecycleCommand.objects.get(task=task).event == "task:create_image_instance"
    # Durable capture commands are delivered by the recovery worker.
    sio_mock.emit.assert_not_called()


async def test_capture_hides_workspaces_of_other_organizations(
    service, image_lifecycle, user
):
    foreign = create_workspace(
        runner=create_runner(create_org()), status="running", created_by=user
    )

    with pytest.raises(WorkspaceNotFoundError):
        await image_lifecycle.create_image_instance(
            workspace_id=foreign.id, name="capture", organization_id=create_org().id
        )
