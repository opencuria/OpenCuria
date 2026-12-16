"""Immutable generation contracts; no runner filesystem changes are involved."""

import uuid
from dataclasses import replace

import pytest
from django.db import IntegrityError, connection, transaction

from apps.runners.domain.image_results import BuildResult, CaptureResult
from apps.runners.models.images import (
    ImageInstance,
)
from apps.runners.models.workspaces import (
    Task,
    Workspace,
)
from apps.runners.repositories.image_generations import (
    ImageGenerationRepository as Generations,
)
from apps.runners.repositories.workspaces import NewWorkspace
from tests.apps.runners.factories import (
    capture_version_fields,
    create_workspace,
    owner_of,
)
from tests.apps.runners.support.workflows import finish_build, request_build, required


@pytest.mark.django_db
def test_new_generation_snapshot_failed_rebuild_and_pins(definition, runner, user):
    job, first, task = request_build(definition, runner, user)
    revision = required(first.revision)
    assert revision.recipe["packages"] == ["git"]
    assert revision.rendered_input == {
        "init_script": "#!/bin/bash\napt-get install -y git\n"
    }
    assert str(first.id) in first.runner_ref
    assert str(job.id) not in first.runner_ref
    assert finish_build(job, first, task)
    ws = create_workspace(runner=runner, created_by=user, base_image_instance=first)
    definition.packages = ["curl"]
    definition.save()
    assert job.generations.count() == 1  # Editing does not build.
    job, second, task2 = request_build(
        definition, runner, user, "#!/bin/bash\napt-get install -y curl\n"
    )
    assert first.id != second.id
    assert first.revision_id != second.revision_id
    assert finish_build(job, second, task2, error="build failed")
    job.refresh_from_db()
    first.refresh_from_db()
    ws.refresh_from_db()
    assert job.current_generation_id == first.id
    assert job.status == "active"
    assert first.status == "ready"
    assert ws.base_image_instance_id == first.id
    revision = required(first.revision)
    assert revision.recipe["packages"] == ["git"]
    with pytest.raises(ValueError, match="immutable"):
        revision.save()


@pytest.mark.django_db
def test_latest_requested_wins_out_of_order(definition, runner, user):
    job, older, old_task = request_build(definition, runner, user)
    job, newer, new_task = request_build(definition, runner, user)
    assert finish_build(job, newer, new_task)
    assert finish_build(job, older, old_task)
    job.refresh_from_db()
    older.refresh_from_db()
    assert job.current_generation_id == newer.id
    assert older.status == "ready"  # Old generations stay visible.
    assert not finish_build(job, older, old_task, error="late failure")
    with transaction.atomic(), pytest.raises(Exception, match="current"):
        Generations.validate_selection(older.id)


@pytest.mark.django_db
def test_callback_wrong_task_runner_target_and_deleting(definition, runner, user):
    job, image, task = request_build(definition, runner, user)
    assert not Generations.finish(
        BuildResult(
            task_id=str(task.id),
            build_job_id=str(job.id),
            runner_id=str(uuid.uuid4()),
            runner_ref=image.runner_ref,
        )
    )
    assert not Generations.finish(
        BuildResult(
            task_id=str(uuid.uuid4()),
            build_job_id=str(job.id),
            runner_id=str(runner.id),
            runner_ref=image.runner_ref,
        )
    )
    assert not Generations.finish(
        BuildResult(
            task_id=str(task.id),
            build_job_id=str(job.id),
            runner_id=str(runner.id),
            runner_ref="wrong target",
        )
    )
    assert not Generations.finish(
        BuildResult(
            task_id=str(task.id),
            build_job_id=str(uuid.uuid4()),
            runner_id=str(runner.id),
            runner_ref=image.runner_ref,
        )
    )
    task.type = "delete_image"
    task.save()
    assert not finish_build(job, image, task)
    task.type = "build_image"
    task.save()
    image.status = "deleting"
    image.save()
    assert not finish_build(job, image, task)
    image.refresh_from_db()
    assert image.status == "deleting"
    assert ImageInstance.objects.count() == 1


@pytest.mark.django_db
def test_local_constraints_and_creator_preservation(definition, runner, user):
    _job, image, _task = request_build(definition, runner, user)
    with pytest.raises(IntegrityError), transaction.atomic():
        ImageInstance.objects.filter(id=image.id).update(size_bytes=-1)
    with pytest.raises(IntegrityError), transaction.atomic():
        ImageInstance.objects.create(runner=runner, name="invalid capture")
    with transaction.atomic():
        ImageInstance.objects.filter(id=image.id).update(creating_task_id=uuid.uuid4())
        with pytest.raises(IntegrityError):
            connection.check_constraints()
        transaction.set_rollback(True)
    user.delete()
    image.refresh_from_db()
    assert image.created_by_id is None


@pytest.mark.django_db
def test_capture_no_fallback_wrong_workspace_and_no_revival(runner, user):
    ws = create_workspace(
        runner=runner,
        created_by=user,
    )
    task = Task.objects.create(
        runner=runner, workspace=ws, type="create_image_instance"
    )
    report = CaptureResult(
        task_id=task.id,
        workspace_id=ws.id,
        runner_id=runner.id,
        runner_ref="/capture.qcow2",
    )
    assert not Generations.capture_result(report)  # Never invent an image.
    image = ImageInstance.objects.create(
        runner=runner,
        origin_workspace=ws,
        name="capture",
        status="capturing",
        creating_task=task,
        **capture_version_fields(runner, user),
    )
    assert not Generations.capture_result(replace(report, workspace_id=uuid.uuid4()))
    image.status = "deleting"
    image.save()
    assert not Generations.capture_result(report)
    image.status = "capturing"
    image.save()
    assert Generations.capture_result(report)
    assert not Generations.capture_result(replace(report, error="late failure"))
    image.refresh_from_db()
    assert image.status == "ready"


@pytest.mark.django_db
def test_deletion_callback_exact_attempt_target(runner, user):
    task = Task.objects.create(runner=runner, type="delete_image")
    image = ImageInstance.objects.create(
        runner=runner,
        name="delete",
        status="deleting",
        deleting_task=task,
        runner_ref="/delete.qcow2",
        **capture_version_fields(runner, user),
    )
    assert Generations.delete_result(task_id=uuid.uuid4(), runner_id=runner.id) is None
    assert (
        Generations.delete_result(
            task_id=task.id, runner_id=runner.id, image_id=uuid.uuid4()
        )
        is None
    )
    assert (
        Generations.delete_result(
            task_id=task.id, runner_id=runner.id, runner_ref="/wrong.qcow2"
        )
        is None
    )
    assert Generations.delete_result(task_id=task.id, runner_id=uuid.uuid4()) is None
    deleted = Generations.delete_result(task_id=task.id, runner_id=runner.id)
    assert deleted is not None
    assert deleted.id == image.id
    assert (
        Generations.delete_result(
            task_id=task.id, runner_id=runner.id, error="late failure"
        )
        is None
    )


@pytest.mark.django_db
def test_selection_revalidated_under_workspace_transaction(definition, runner, user):
    from apps.runners.services.workspace_configuration import (
        WorkspaceConfigurationService,
        WorkspaceSelection,
    )
    from common.exceptions import ConflictError

    job, image, task = request_build(definition, runner, user)
    assert finish_build(job, image, task)
    image.status = "deleting"
    image.save()
    with pytest.raises(ConflictError, match="ready"):
        WorkspaceConfigurationService().create(
            NewWorkspace(
                base_image_instance=image,
                workspace_id=uuid.uuid4(),
                runner=runner,
                organization_id=owner_of(runner).id,
                name="Workspace",
                created_by=user,
                qemu_vcpus=runner.qemu_default_vcpus,
                qemu_memory_mb=runner.qemu_default_memory_mb,
                qemu_disk_size_gb=runner.qemu_default_disk_size_gb,
            ),
            WorkspaceSelection(
                organization_id=runner.organization_id, credentials=[], plugin_ids=[]
            ),
            task_id=uuid.uuid4(),
        )
    assert not Workspace.objects.filter(base_image_instance=image).exists()


@pytest.mark.django_db
def test_identity_immutable_and_progress_task_bound(definition, runner, user):
    job, image, task = request_build(definition, runner, user)
    image.runner_ref = "overwritten"
    with pytest.raises(ValueError, match="immutable"):
        image.save()
    image.refresh_from_db()
    Generations.progress(
        build_job_id=job.id,
        task_id=uuid.uuid4(),
        runner_id=runner.id,
        line="wrong",
        max_chars=100,
    )
    job.refresh_from_db()
    assert job.build_log == ""
    assert finish_build(job, image, task)
    Generations.progress(
        build_job_id=job.id,
        task_id=task.id,
        runner_id=runner.id,
        line="late",
        max_chars=100,
    )
    job.refresh_from_db()
    assert job.status == "active"
    assert job.build_log == ""


@pytest.mark.django_db
def test_failed_build_log_ends_with_its_reason_and_stale_reports_add_nothing(
    definition, runner, user
):
    job, image, task = request_build(definition, runner, user)
    Generations.progress(
        build_job_id=str(job.id),
        task_id=str(task.id),
        runner_id=str(runner.id),
        line="Using base image ubuntu.img",
        max_chars=Generations.BUILD_LOG_MAX_CHARS,
    )
    assert not finish_build(job, image, Task(id=uuid.uuid4()), error="stale")
    assert finish_build(job, image, task, error="The runner could not complete it.")
    job.refresh_from_db()
    assert (job.status, job.build_log) == (
        "failed",
        "Using base image ubuntu.img\nBuild failed: The runner could not complete it.\n",
    )
    job, retried, retry_task = request_build(definition, runner, user)
    assert job.build_log == ""
    assert finish_build(job, retried, retry_task)
    job.refresh_from_db()
    assert (job.status, job.build_log) == ("active", "")
