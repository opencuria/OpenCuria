"""Cancelling and reconfirming durable deletions against later builds and generations."""

from unittest.mock import AsyncMock

import pytest

from apps.runners.domain.deletion import DeletionTarget
from apps.runners.domain.image_results import BuildResult
from apps.runners.models.images import (
    ImageBuildJob,
    ImageDefinition,
    ImageDeletionRequest,
)
from apps.runners.repositories.deletion import DeletionRepository as Repo
from apps.runners.repositories.deletion_progress import (
    DeletionProgressRepository as Progress,
)
from apps.runners.services.composition import RunnerService
from common.exceptions import ConflictError
from tests.apps.runners.factories import create_workspace
from tests.apps.runners.support.workflows import (
    dispatched,
    finish_deletion,
    observe,
    published_image,
    request_deletion,
    resource,
)

pytestmark = pytest.mark.django_db(transaction=True)


def test_cancel_retirement_and_changed_preview(runner, user):
    base = published_image(runner, user)
    observe(runner, [resource(base)])
    preview = Repo.preview(DeletionTarget(runner.organization_id, "image", base.id))
    # Refreshing timestamps/sequences alone must not change fingerprint.
    observe(runner, [resource(base)])
    assert (
        Repo.preview(DeletionTarget(runner.organization_id, "image", base.id))[
            "fingerprint"
        ]
        == preview["fingerprint"]
    )
    plan = request_deletion(runner, user, base, True)
    base.refresh_from_db()
    assert base.status == "pending_deletion"
    assert Repo.cancel(runner.organization_id, plan["id"])["phase"] == "cancelled"
    base.refresh_from_db()
    assert base.status == "ready"
    plan = request_deletion(runner, user, base, True)
    ws = create_workspace(
        runner=runner, created_by=user, name="external", base_image_instance=base
    )
    observe(runner, [resource(base), resource(ws, [base.runner_ref])])
    Progress.tick()
    assert (
        ImageDeletionRequest.objects.get(pk=plan["id"]).phase
        == "reconfirmation_required"
    )
    assert not dispatched().exists()
    with pytest.raises(ConflictError):
        Repo.request(
            DeletionTarget(runner.organization_id, "image", base.id),
            user,
            mode="force",
            fingerprint=preview["fingerprint"],
        )
    fresh = Repo.preview(DeletionTarget(runner.organization_id, "image", base.id))
    Repo.request(
        DeletionTarget(runner.organization_id, "image", base.id),
        user,
        mode="force",
        fingerprint=fresh["fingerprint"],
    )
    Progress.tick()
    assert dispatched().get().workspace_id == ws.id


def test_reconfirmation_new_leaves_preserves_prepared_task(runner, user):
    base = published_image(runner, user)
    observe(runner, [resource(base)])
    request_deletion(runner, user, base, True)
    Progress.tick()
    original = dispatched().get()
    ws = create_workspace(
        runner=runner,
        created_by=user,
        name="new",
        status="stopped",
        base_image_instance=base,
    )
    observe(runner, [resource(base), resource(ws, [base.runner_ref])])
    assert not Progress.delivery_allowed(original.id)
    fresh = Repo.preview(DeletionTarget(runner.organization_id, "image", base.id))
    Repo.request(
        DeletionTarget(runner.organization_id, "image", base.id),
        user,
        mode="force",
        fingerprint=fresh["fingerprint"],
    )
    Progress.tick()
    assert dispatched().count() == 2
    child = dispatched().get(workspace=ws)
    assert not Progress.delivery_allowed(original.id)
    assert Progress.delivery_allowed(child.id)
    finish_deletion(RunnerService(sio_server=AsyncMock()), runner, child.id)
    observe(runner, [resource(base)])
    Progress.tick()
    assert Progress.delivery_allowed(original.id)
    assert dispatched().count() == 2


@pytest.mark.parametrize("target", ["assignment", "definition", "image"])
@pytest.mark.parametrize("rebuild", [False, True])
@pytest.mark.parametrize("failed", [False, True])
def test_cancel_reconciles_latest_build(runner, user, target, rebuild, failed):
    from apps.runners.repositories.image_generations import (
        ImageGenerationRepository as Generations,
    )

    definition = ImageDefinition.objects.create(
        organization=runner.organization,
        name="cancel recipe",
    )

    def allocate():
        return Generations.request(
            definition=definition,
            runner=runner,
            created_by=user,
            rendered_input={"init_script": "#!/bin/bash\n"},
        )

    job, first, task = allocate()
    old_default = None
    if rebuild:
        assert Generations.finish(
            BuildResult(
                task_id=task.id,
                build_job_id=job.id,
                runner_id=runner.id,
                runner_ref=first.runner_ref,
            )
        )
        old_default = first.id
        job, latest, task = allocate()
    else:
        latest = first
    identity = {"assignment": job.id, "definition": definition.id, "image": latest.id}[
        target
    ]
    plan = Repo.request(DeletionTarget(runner.organization_id, target, identity), user)
    assert Generations.finish(
        BuildResult(
            task_id=task.id,
            build_job_id=job.id,
            runner_id=runner.id,
            runner_ref=latest.runner_ref,
            error="failed" if failed else None,
        )
    )
    job.refresh_from_db()
    assert job.current_generation_id == old_default
    Repo.cancel(runner.organization_id, plan["id"])
    job.refresh_from_db()
    latest.refresh_from_db()
    task.refresh_from_db()
    assert latest.status == ("failed" if failed else "ready")
    assert task.status == ("failed" if failed else "completed")
    assert job.current_generation_id == (old_default if failed else latest.id)
    assert job.pending_generation_id is None
    assert job.status == ("failed" if failed and not rebuild else "active")


@pytest.mark.parametrize("target", ["assignment", "definition"])
@pytest.mark.parametrize("failed", [False, True])
def test_cancel_preserves_deactivation_and_superseded_build(
    runner, user, target, failed
):
    from apps.runners.repositories.image_generations import (
        ImageGenerationRepository as Generations,
    )

    definition = ImageDefinition.objects.create(
        organization=runner.organization,
        name="inactive recipe",
    )
    job, older, old_task = Generations.request(
        definition=definition, runner=runner, rendered_input={}
    )
    job, latest, task = Generations.request(
        definition=definition, runner=runner, rendered_input={}
    )
    ImageBuildJob.objects.filter(pk=job.id).update(status="deactivated")
    plan = Repo.request(
        DeletionTarget(
            runner.organization_id,
            target,
            job.id if target == "assignment" else definition.id,
        ),
        user,
    )
    assert Generations.finish(
        BuildResult(
            task_id=task.id,
            build_job_id=job.id,
            runner_id=runner.id,
            runner_ref=latest.runner_ref,
            error="failed" if failed else None,
        )
    )
    Repo.cancel(runner.organization_id, plan["id"])
    job.refresh_from_db()
    assert job.status == "deactivated"
    assert job.current_generation_id == (None if failed else latest.id)
    assert Generations.finish(
        BuildResult(
            task_id=old_task.id,
            build_job_id=job.id,
            runner_id=runner.id,
            runner_ref=older.runner_ref,
        )
    )
    job.refresh_from_db()
    assert job.current_generation_id == (None if failed else latest.id)
    assert job.status == "deactivated"


@pytest.mark.parametrize("target", ["assignment", "definition"])
def test_cancel_then_independent_generation_retirement(runner, user, target):
    from apps.runners.repositories.image_generations import (
        ImageGenerationRepository as Generations,
    )

    definition = ImageDefinition.objects.create(
        organization=runner.organization,
        name="retired recipe",
    )
    job, older, old_task = Generations.request(
        definition=definition, runner=runner, rendered_input={}
    )
    job, latest, task = Generations.request(
        definition=definition, runner=runner, rendered_input={}
    )
    plan = Repo.request(
        DeletionTarget(
            runner.organization_id,
            target,
            job.id if target == "assignment" else definition.id,
        ),
        user,
    )
    Repo.cancel(runner.organization_id, plan["id"])
    separate = Repo.request(
        DeletionTarget(runner.organization_id, "image", latest.id), user
    )
    assert Generations.finish(
        BuildResult(
            task_id=task.id,
            build_job_id=job.id,
            runner_id=runner.id,
            runner_ref=latest.runner_ref,
        )
    )
    # Replaying cancellation must not undo the independent retirement.
    Repo.cancel(runner.organization_id, plan["id"])
    job.refresh_from_db()
    assert job.current_generation_id is None
    assert Generations.finish(
        BuildResult(
            task_id=old_task.id,
            build_job_id=job.id,
            runner_id=runner.id,
            runner_ref=older.runner_ref,
        )
    )
    job.refresh_from_db()
    assert job.current_generation_id is None
    Repo.cancel(runner.organization_id, separate["id"])
    job.refresh_from_db()
    assert job.current_generation_id == latest.id
