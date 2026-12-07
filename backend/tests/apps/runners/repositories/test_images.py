"""Image persistence: versions, recipes, runner builds and their reconciliation."""

from __future__ import annotations

import uuid

import pytest
from django.utils import timezone

from apps.runners.enums import TaskStatus, TaskType
from apps.runners.models.images import (
    ImageBuildJob,
    ImageDefinition,
    ImageDeletionRequest,
    ImageInstance,
)
from apps.runners.models.inventory import (
    InventoryResource,
    InventoryRuntime,
    InventorySnapshot,
)
from apps.runners.models.workspaces import Task
from apps.runners.repositories.images import (
    ImageAssignmentRepository,
    ImageBuildJobRepository,
    ImageDefinitionRepository,
    ImageInstanceRepository,
)
from common.exceptions import ConflictError
from tests.apps.runners.factories import (
    build_version_fields,
    create_built_image,
    create_image,
    create_org,
    create_runner,
)

pytestmark = pytest.mark.django_db

GIB = 1 << 30


def _observe(
    runner,
    image,
    virtual: int,
    *,
    complete: bool = True,
    snapshot_complete: bool | None = None,
    **fields,
):
    snapshot = InventorySnapshot.objects.create(
        runner=runner,
        session="s",
        epoch=uuid.uuid4(),
        sequence=1,
        complete=complete if snapshot_complete is None else snapshot_complete,
    )
    runtime = InventoryRuntime.objects.create(
        snapshot=snapshot, collected_at=timezone.now(), complete=complete
    )
    defaults = {"managed": True, "state": "present"}
    return InventoryResource.objects.create(
        runtime=runtime,
        physical_id=str(uuid.uuid4()),
        kind="image",
        image=image,
        virtual_bytes=virtual,
        **{**defaults, **fields},
    )


def test_the_disk_floor_grows_from_complete_managed_inventory(runner, user):
    image = create_image(runner, user, min_disk_size_gb=10)
    _observe(runner, image, 30 * GIB + 1)
    _observe(runner, image, 90 * GIB, complete=False)
    _observe(runner, image, 95 * GIB, snapshot_complete=False)
    _observe(runner, image, 80 * GIB, managed=False)
    _observe(runner, image, 70 * GIB, state="unknown")
    ImageInstanceRepository.populate_disk_floor(image)
    assert ImageInstance.objects.get(id=image.id).min_disk_size_gb == 31


def test_the_disk_floor_never_shrinks(runner, user):
    image = create_image(runner, user, min_disk_size_gb=40)
    _observe(runner, image, 20 * GIB)
    assert ImageInstanceRepository.populate_disk_floor(image).min_disk_size_gb == 40


def test_version_states_change_only_as_named(runner, user):
    retired = create_image(runner, user, status=ImageInstance.Status.RETIRED)
    failed = create_image(runner, user, status=ImageInstance.Status.FAILED)
    ImageInstanceRepository.mark_ready_from_retired(retired.id)
    ImageInstanceRepository.mark_ready_from_retired(failed.id)
    assert ImageInstance.objects.get(id=retired.id).status == "ready"
    assert ImageInstance.objects.get(id=failed.id).status == "failed"
    ImageInstanceRepository.mark_delete_failed(retired.id, error="busy")
    stored = ImageInstance.objects.get(id=retired.id)
    assert (stored.status, stored.delete_last_error) == ("delete_failed", "busy")
    ImageInstanceRepository.mark_deleted(retired.id)
    stored = ImageInstance.objects.get(id=retired.id)
    assert stored.status == "deleted"
    assert stored.deleted_at is not None
    assert stored.delete_confirmed_at is not None


def test_versions_are_found_by_id_or_by_the_build_they_serve(runner, user):
    built = create_built_image(runner, user)
    assert ImageInstanceRepository.get_by_id(built.id) == built
    assert ImageInstanceRepository.get_by_id(uuid.uuid4()) is None
    assert built.build_job_id is not None
    assert ImageInstanceRepository.get_by_build_job_id(built.build_job_id) == built


def test_recipe_edits_skip_unset_fields_and_stop_once_removal_started(organization):
    recipe = ImageDefinitionRepository.create(
        name="R", organization=organization, packages=["git"]
    )
    updated = ImageDefinitionRepository.update_recipe(
        recipe.id, {"packages": ["curl"], "description": None}
    )
    assert (updated.packages, updated.description) == (["curl"], "")
    ImageDefinition.objects.filter(id=recipe.id).update(status="deleting")
    with pytest.raises(ConflictError, match="being removed"):
        ImageDefinitionRepository.update_recipe(recipe.id, {"packages": []})


def test_copies_get_the_next_free_name(organization):
    assert ImageDefinitionRepository.copy_name("  ", organization.id) == "image"
    ImageDefinition.objects.create(name="Base", organization=organization)
    ImageDefinition.objects.create(name="Base (Copy)", organization=organization)
    assert (
        ImageDefinitionRepository.copy_name("Base", organization.id) == "Base (Copy 2)"
    )
    assert ImageDefinitionRepository.copy_name("Base", create_org().id) == "Base"
    long = "x" * 255
    ImageDefinition.objects.create(name=long, organization=organization)
    copy = ImageDefinitionRepository.copy_name(long, organization.id)
    assert (len(copy), copy.endswith(" (Copy)")) == (255, True)


def test_recipe_lists_show_global_and_own_recipes_with_build_counts(
    organization, runner, user
):
    built = create_built_image(runner, user)
    assert built.build_job is not None
    recipe = built.build_job.image_definition
    ImageBuildJob.objects.create(
        image_definition=recipe, runner=create_runner(organization), status="failed"
    )
    standard = ImageDefinition.objects.create(name="Std")
    ImageDefinition.objects.create(name="Theirs", organization=create_org())
    ImageDefinition.objects.create(
        name="Gone", organization=organization, status="deleted"
    )
    listed = {
        row.name: row for row in ImageDefinitionRepository.list_by_org(organization.id)
    }
    assert {recipe.name, standard.name} <= set(listed)
    assert not {"Theirs", "Gone"} & set(listed)
    expected = {"active": 1, "building": 0, "failed": 1, "inactive": 0, "removing": 0}
    assert ImageDefinitionRepository.build_summary(listed[recipe.name]) == expected
    assert ImageDefinitionRepository.build_summary(recipe) == expected


def test_unannotated_summaries_count_each_status_family(organization):
    recipe = ImageDefinition.objects.create(name="R", organization=organization)
    for status in ("pending", "building", "deactivated", "deleting", "deleted"):
        ImageBuildJob.objects.create(
            image_definition=recipe, runner=create_runner(organization), status=status
        )
    assert ImageDefinitionRepository.build_summary(recipe) == {
        "active": 0,
        "building": 2,
        "failed": 0,
        "inactive": 1,
        "removing": 1,
    }


def test_recipes_are_visible_globally_or_to_their_organization(organization):
    own = ImageDefinition.objects.create(name="Own", organization=organization)
    standard = ImageDefinition.objects.create(name="Std")
    other = create_org()
    assert ImageDefinitionRepository.get_by_id_and_org(own.id, organization.id) == own
    assert ImageDefinitionRepository.get_by_id_and_org(own.id, other.id) is None
    assert (
        ImageDefinitionRepository.get_by_id_and_org(standard.id, other.id) == standard
    )
    assert not ImageDefinitionRepository.has_versions(own.id)


def test_a_recipe_is_restored_only_without_a_live_deletion(organization, user):
    recipe = ImageDefinition.objects.create(
        name="R",
        organization=organization,
        status="delete_failed",
        delete_last_error="x",
    )
    request = ImageDeletionRequest.objects.create(
        organization=organization,
        requested_by=user,
        target_type="definition",
        target_id=recipe.id,
    )
    with pytest.raises(ConflictError, match="Cancel or resolve deletion"):
        ImageDefinitionRepository.activate(recipe.id)
    request.phase = "cancelled"
    request.save(update_fields=["phase"])
    ImageDefinitionRepository.activate(recipe.id)
    recipe.refresh_from_db()
    assert (recipe.status, recipe.delete_last_error) == ("active", "")
    ImageDefinitionRepository.mark_delete_failed(recipe.id, error="again")
    assert ImageDefinition.objects.get(id=recipe.id).status == "delete_failed"


def test_builds_are_activated_or_parked_unless_being_removed(runner, organization):
    recipe = ImageDefinition.objects.create(name="R", organization=organization)
    parked = ImageBuildJobRepository.ensure_inactive(recipe, runner)
    assert parked.status == "deactivated"
    assert ImageBuildJobRepository.activate(parked.id).status == "active"
    assert ImageBuildJobRepository.ensure_inactive(recipe, runner).id == parked.id
    ImageBuildJobRepository.mark_delete_failed(parked.id, error="busy")
    with pytest.raises(ConflictError, match="being removed"):
        ImageBuildJobRepository.activate(parked.id)
    with pytest.raises(ConflictError, match="being removed"):
        ImageBuildJobRepository.ensure_inactive(recipe, runner)
    ImageBuildJob.objects.filter(id=parked.id).update(status="deleting")
    assert ImageBuildJobRepository.has_in_progress_deletes_for_definition(recipe.id)


def test_builds_are_scoped_to_their_runner_organization(runner, organization):
    standard = ImageDefinition.objects.create(name="Std")
    job = ImageBuildJob.objects.create(image_definition=standard, runner=runner)
    assert (
        ImageBuildJobRepository.get_for_org(standard.id, runner.id, organization.id)
        == job
    )
    assert (
        ImageBuildJobRepository.get_for_org(standard.id, runner.id, create_org().id)
        is None
    )
    assert ImageBuildJobRepository.get(standard.id, runner.id) == job
    assert ImageBuildJobRepository.get_by_id(job.id) == job
    assert ImageBuildJobRepository.get_by_id(uuid.uuid4()) is None
    listed = ImageBuildJobRepository.list_for_definition(
        standard.id, organization_id=organization.id
    )
    assert [row.id for row in listed] == [job.id]
    assert (
        ImageBuildJobRepository.list_for_definition(
            standard.id, organization_id=create_org().id
        ).count()
        == 0
    )


def _requested_build(runner, user, *, current: bool, job_status: str = "building"):
    task = Task.objects.create(runner=runner, type=TaskType.BUILD_IMAGE)
    fields = build_version_fields(runner)
    job = fields["build_job"]
    assert isinstance(job, ImageBuildJob)
    image = ImageInstance.objects.create(
        **fields, runner=runner, name="v", status="building", creating_task=task
    )
    if current:
        job.current_generation = ImageInstance.objects.create(
            **build_version_fields(runner, build_job=job),
            runner=runner,
            name="older",
            status="ready",
        )
    job.build_task = task
    job.pending_generation = image
    job.status = job_status
    job.save()
    return task, job, image


def _finish(task, image, task_status: str, image_status: str) -> None:
    Task.objects.filter(id=task.id).update(
        status=task_status, completed_at=timezone.now()
    )
    ImageInstance.objects.filter(id=image.id).update(status=image_status)


def test_a_finished_build_becomes_the_current_generation(runner, user):
    task, job, image = _requested_build(runner, user, current=False)
    ImageAssignmentRepository.reconcile(job)
    assert ImageBuildJob.objects.get(id=job.id).pending_generation_id == image.id
    _finish(task, image, TaskStatus.COMPLETED, "ready")
    ImageAssignmentRepository.reconcile(job)
    job.refresh_from_db()
    assert (job.current_generation_id, job.pending_generation_id, job.status) == (
        image.id,
        None,
        "active",
    )
    assert job.built_at is not None


def test_a_failed_rebuild_keeps_the_serving_version(runner, user):
    task, job, image = _requested_build(runner, user, current=True, job_status="active")
    current = job.current_generation_id
    _finish(task, image, TaskStatus.FAILED, "failed")
    ImageAssignmentRepository.reconcile(job)
    job.refresh_from_db()
    assert (job.current_generation_id, job.status) == (current, "active")


@pytest.mark.parametrize(
    ("job_status", "expected"),
    [("building", "failed"), ("deactivated", "deactivated"), ("deleting", "deleting")],
)
def test_a_failed_first_build_fails_only_a_selectable_line(
    runner, user, job_status, expected
):
    task, job, image = _requested_build(
        runner, user, current=False, job_status=job_status
    )
    _finish(task, image, TaskStatus.FAILED, "failed")
    ImageAssignmentRepository.reconcile(job)
    job.refresh_from_db()
    assert (job.status, job.pending_generation_id) == (expected, None)


def test_a_parked_or_removed_line_is_not_reactivated_by_its_build(runner, user):
    task, job, image = _requested_build(
        runner, user, current=False, job_status="deactivated"
    )
    _finish(task, image, TaskStatus.COMPLETED, "ready")
    ImageAssignmentRepository.reconcile(job)
    job.refresh_from_db()
    assert (job.status, job.current_generation_id) == ("deactivated", image.id)
