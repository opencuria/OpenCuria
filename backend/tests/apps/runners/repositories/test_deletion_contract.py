"""Durable deletion contract: exact graph, retirement, evidence and bottom-up order."""

import uuid
from datetime import timedelta
from unittest.mock import AsyncMock

import pytest
from django.utils import timezone

from apps.runners.domain.deletion import DeletionTarget
from apps.runners.models.images import (
    ImageBuildJob,
    ImageDefinition,
    ImageDeletionRequest,
    ImageInstance,
)
from apps.runners.models.inventory import InventorySnapshot
from apps.runners.models.workspaces import (
    LifecycleCommand,
    Task,
    Workspace,
)
from apps.runners.repositories.deletion import DeletionRepository as Repo
from apps.runners.repositories.deletion_progress import (
    DeletionProgressRepository as Progress,
)
from apps.runners.services.composition import RunnerService
from apps.runners.services.operation_results import apply_result
from common.exceptions import ConflictError, NotFoundError
from tests.apps.runners.factories import create_workspace
from tests.apps.runners.support.workflows import (
    dispatched,
    finish_deletion,
    has_busy_agent,
    observe,
    published_image,
    request_deletion,
    resource,
)

pytestmark = pytest.mark.django_db(transaction=True)


@pytest.mark.parametrize("complete", [False, True])
def test_only_complete_physical_cycle_requires_admin_repair(runner, user, complete):
    """Incomplete evidence waits; a proven cycle admits no deletion effects."""
    base = published_image(runner, user)
    dependent = published_image(runner, user, "dependent")
    observe(
        runner,
        [
            resource(base, [dependent.runner_ref]),
            resource(dependent, [base.runner_ref]),
        ],
        complete=complete,
    )
    plan = request_deletion(runner, user, base, force=complete)
    Progress.tick()
    row = ImageDeletionRequest.objects.get(pk=plan["id"])
    assert not dispatched().exists()
    if not complete:
        assert row.phase == "waiting_inventory"
        return
    assert row.phase == "attention_required"
    assert "physical dependency cycle" in row.diagnostic
    assert Repo.output(row)["can_cancel"]
    assert Repo.cancel(runner.organization_id, row.id)["phase"] == "cancelled"
    base.refresh_from_db()
    dependent.refresh_from_db()
    assert base.status == dependent.status == "ready"


def test_cycle_repair_is_rechecked_and_changed_approval_is_required(runner, user):
    base = published_image(runner, user)
    dependent = published_image(runner, user, "dependent")
    observe(
        runner,
        [
            resource(base, [dependent.runner_ref]),
            resource(dependent, [base.runner_ref]),
        ],
    )
    plan = request_deletion(runner, user, base, force=True)
    Progress.tick()
    assert ImageDeletionRequest.objects.get(pk=plan["id"]).phase == "attention_required"
    observe(runner, [resource(base), resource(dependent, [base.runner_ref])])
    Progress.tick()
    assert (
        ImageDeletionRequest.objects.get(pk=plan["id"]).phase
        == "reconfirmation_required"
    )
    assert not dispatched().exists()
    request_deletion(runner, user, base, force=True)
    Progress.tick()
    row = ImageDeletionRequest.objects.get(pk=plan["id"])
    assert row.phase == "executing"
    assert list(row.children) == ["image:" + str(dependent.id)]


def test_confirmed_success_without_tombstone_requires_repair_not_guessed_deletion(
    runner, user
):
    base = published_image(runner, user)
    observe(runner, [resource(base)])
    plan = request_deletion(runner, user, base, force=True)
    Progress.tick()
    row = ImageDeletionRequest.objects.get(pk=plan["id"])
    child_id = next(iter(row.children.values()))
    Task.objects.filter(pk=child_id).update(
        status="completed", completed_at=timezone.now()
    )
    LifecycleCommand.objects.filter(task_id=child_id).update(phase="result")
    Progress.tick()
    row.refresh_from_db()
    base.refresh_from_db()
    assert row.phase == "attention_required"
    assert "matching resource tombstone" in row.diagnostic
    assert base.status == "deleting"
    assert not Repo.output(row)["can_cancel"]
    # Restoring the record and proving physical absence clears attention on the
    # ordinary tick. Neither an acknowledgement nor an elapsed timer does so.
    ImageInstance.objects.filter(pk=base.id).update(status="deleted")
    observe(runner, [])
    Progress.tick()
    row.refresh_from_db()
    assert row.phase == "completed"
    assert dispatched().count() == 1


def test_force_physical_chain_excludes_independent_capture(runner, user):
    base = published_image(runner, user)
    w1 = create_workspace(
        runner=runner,
        created_by=user,
        name="w1",
        status="stopped",
        base_image_instance=base,
    )
    capture = published_image(runner, user, "dependent", origin_workspace=w1)
    independent = published_image(runner, user, "independent", origin_workspace=w1)
    w2 = create_workspace(
        runner=runner,
        created_by=user,
        name="w2",
        status="running",
        base_image_instance=capture,
    )
    actual = [
        resource(base),
        resource(w1, [base.runner_ref]),
        resource(capture, ["/workspaces/" + str(w1.id)]),
        resource(w2, [capture.runner_ref]),
        resource(independent),
    ]
    observe(runner, actual)
    preview = Repo.preview(DeletionTarget(runner.organization_id, "image", base.id))
    assert preview["counts"] == {"images": 2, "workspaces": 2}
    assert str(independent.id) not in [i["id"] for i in preview["images"]]
    base.refresh_from_db()
    assert base.status == "ready"
    assert not dispatched().exists()
    plan = request_deletion(runner, user, base, True)
    service = RunnerService(sio_server=AsyncMock())
    for obj in [w2, capture, w1, base]:
        Progress.tick()
        row = ImageDeletionRequest.objects.get(pk=plan["id"])
        key = ("workspace:" if isinstance(obj, Workspace) else "image:") + str(obj.id)
        assert key in row.children
        task_id = row.children[key]
        command = LifecycleCommand.objects.get(task_id=task_id)
        assert command.target == str(obj.id)
        assert command.event
        assert command.payload.get("image_ref", str(obj.id)) == (
            obj.runner_ref if isinstance(obj, ImageInstance) else str(obj.id)
        )
        with pytest.raises(ConflictError, match="no undo"):
            Repo.cancel(runner.organization_id, row.id)
        Progress.tick()
        assert dispatched().count() == len(row.children)
        finish_deletion(service, runner, task_id)
        Progress.tick()
        assert ImageDeletionRequest.objects.get(pk=row.id).phase == "waiting_inventory"
        actual = [r for r in actual if r["resource_id"] != resource(obj)["resource_id"]]
        observe(runner, actual)
    Progress.tick()
    assert ImageDeletionRequest.objects.get(pk=plan["id"]).phase == "completed"
    independent.refresh_from_db()
    assert independent.status == "ready"
    assert Workspace.objects.filter(pk__in=[w1.id, w2.id]).count() == 2


@pytest.mark.parametrize(
    "status", ["running", "stopped", "deleting", "pending_deletion"]
)
def test_deferred_waits_for_every_pin_and_auto_advances(runner, user, status):
    base = published_image(runner, user)
    ws = create_workspace(
        runner=runner,
        created_by=user,
        name="pin",
        base_image_instance=base,
        status=status,
    )
    observe(runner, [resource(base), resource(ws, [base.runner_ref])])
    plan = request_deletion(runner, user, base)
    Progress.tick()
    assert ImageDeletionRequest.objects.get(pk=plan["id"]).phase == "waiting_dependency"
    assert not dispatched().exists()
    Workspace.objects.filter(pk=ws.id).update(status="deleted")
    observe(runner, [resource(base)])
    Progress.tick()
    assert LifecycleCommand.objects.get().target == str(base.id)


@pytest.mark.parametrize("bad", ["partial", "stale", "foreign", "unknown", "missing"])
def test_bad_evidence_blocks_even_force(runner, user, bad):
    base = published_image(runner, user)
    actual = [resource(base)]
    if bad in ["foreign", "unknown"]:
        actual.append(
            {
                "resource_id": "foreign",
                "kind": "unknown",
                "managed": False,
                "dependencies": [base.runner_ref],
                "state": "unknown",
            }
        )
    if bad == "missing":
        actual = []
    observe(runner, actual, bad != "partial")
    if bad == "stale":
        InventorySnapshot.objects.update(
            received_at=timezone.now() - timedelta(minutes=10)
        )
    graph = Repo.preview(DeletionTarget(runner.organization_id, "image", base.id))
    assert graph["blockers"]
    with pytest.raises(ConflictError):
        Repo.request(
            DeletionTarget(runner.organization_id, "image", base.id),
            user,
            mode="force",
            fingerprint=graph["fingerprint"],
        )
    request_deletion(runner, user, base)
    Progress.tick()
    assert not dispatched().exists()


@pytest.mark.asyncio
async def test_offline_restart_worker_no_http(runner, user):
    from apps.runners.services.recovery import RecoveryService

    base = published_image(runner, user)
    runner.status = "offline"
    runner.save()
    plan = request_deletion(runner, user, base)
    await RecoveryService().tick(AsyncMock())
    assert ImageDeletionRequest.objects.get(pk=plan["id"]).phase == "waiting_offline"
    assert not dispatched().exists()
    runner.status = "online"
    runner.save()
    observe(runner, [resource(base)])
    transport = AsyncMock()
    await RecoveryService().tick(transport)
    assert transport.emit.await_args.args[0] == "task:delete_image_instance"
    assert transport.emit.await_args.args[1]["target"] == str(base.id)


def test_assignment_all_generations_retired(runner, user):
    definition = ImageDefinition.objects.create(
        organization=runner.organization, name="recipe"
    )
    job = ImageBuildJob.objects.create(runner=runner, image_definition=definition)
    a = published_image(runner, user, "a", build_job=job)
    b = published_image(runner, user, "b", build_job=job)
    observe(runner, [resource(a), resource(b)])
    plan = Repo.request(
        DeletionTarget(runner.organization_id, "assignment", job.id), user
    )
    assert (
        ImageInstance.objects.filter(build_job=job, status="pending_deletion").count()
        == 2
    )
    Progress.tick()
    assert len(ImageDeletionRequest.objects.get(pk=plan["id"]).children) == 1


def _failed_build(runner, user, build_status):
    definition = ImageDefinition.objects.create(
        organization=runner.organization, name="recipe"
    )
    job = ImageBuildJob.objects.create(runner=runner, image_definition=definition)
    build = Task.objects.create(
        id=uuid.uuid4(), runner=runner, type="build_image", status=build_status
    )
    failed = published_image(
        runner, user, "failed", build_job=job, status="failed", creating_task=build
    )
    return job, failed


def test_failed_build_without_image_is_removed_through_the_runner(runner, user):
    """An issued build that failed never blocks deletion; the runner confirms."""
    job, failed = _failed_build(runner, user, "failed")
    observe(runner, [])
    assert (
        Repo.preview(DeletionTarget(runner.organization_id, "assignment", job.id))[
            "blockers"
        ]
        == []
    )
    plan = Repo.request(
        DeletionTarget(runner.organization_id, "assignment", job.id), user
    )

    Progress.tick()

    row = ImageDeletionRequest.objects.get(pk=plan["id"])
    task_id = row.children["image:" + str(failed.id)]
    command = LifecycleCommand.objects.get(task_id=task_id)
    assert command.payload["image_ref"] == failed.runner_ref
    finish_deletion(RunnerService(sio_server=AsyncMock()), runner, task_id)
    observe(runner, [])
    Progress.tick()
    failed.refresh_from_db()
    assert failed.status == "deleted"
    assert ImageDeletionRequest.objects.get(pk=row.id).phase == "completed"


def test_missing_image_of_a_running_build_still_blocks(runner, user):
    """While the build task may still publish, absence proves nothing."""
    job, failed = _failed_build(runner, user, "in_progress")
    observe(runner, [])

    graph = Repo.preview(DeletionTarget(runner.organization_id, "assignment", job.id))

    assert "missing_image:" + str(failed.id) in graph["blockers"]


def test_retirement_blocks_clone_and_capture(runner, user):
    from apps.runners.repositories.image_generations import ImageGenerationRepository
    from apps.runners.services.capture import CaptureService

    base = published_image(runner, user)
    ws = create_workspace(
        runner=runner,
        created_by=user,
        name="source",
        status="stopped",
        base_image_instance=base,
        credentials_present=False,
    )
    request_deletion(runner, user, base)
    from django.db import transaction

    with transaction.atomic(), pytest.raises(ConflictError, match="ready"):
        ImageGenerationRepository.validate_selection(base.id)
    with pytest.raises(ConflictError, match="retired"):
        CaptureService.allocate(ws.id, "new capture", has_busy_agent=has_busy_agent)


def test_false_and_stale_task_success_fenced(runner, user):
    base = published_image(runner, user)
    observe(runner, [resource(base)])
    plan = request_deletion(runner, user, base)
    Progress.tick()
    row = ImageDeletionRequest.objects.get(pk=plan["id"])
    task_id = row.children["image:" + str(base.id)]
    cmd = LifecycleCommand.objects.get(task_id=task_id)
    service = RunnerService(sio_server=AsyncMock())
    data = {
        **cmd.payload,
        "operation_id": task_id,
        "attempt": cmd.attempt,
        "target": str(base.id),
        "runner_id": str(runner.id),
        "result": "not_confirmed",
    }
    assert not apply_result(
        service, str(runner.id), "image_instance:deleted", {**data, "target": "wrong"}
    )
    assert apply_result(service, str(runner.id), "image_instance:deleted", data)
    Progress.tick()
    assert ImageDeletionRequest.objects.get(pk=row.id).phase == "waiting_inventory"
    Progress.tick()
    assert dispatched().count() == 1
    base.refresh_from_db()
    assert base.status != "deleted"


def test_no_ref_ready_is_not_proof_of_no_bytes(runner, user):
    base = published_image(runner, user)
    ImageInstance.objects.filter(pk=base.id).update(runner_ref="")
    observe(runner, [])
    request_deletion(runner, user, base)
    Progress.tick()
    base.refresh_from_db()
    assert base.status == "pending_deletion"
    assert not dispatched().exists()


def test_definition_own_assignments_and_global_readonly(runner, user):
    definition = ImageDefinition.objects.create(
        organization=runner.organization, name="all"
    )
    job = ImageBuildJob.objects.create(runner=runner, image_definition=definition)
    a = published_image(runner, user, "a", build_job=job)
    b = published_image(runner, user, "b", build_job=job)
    observe(runner, [resource(a), resource(b)])
    plan = Repo.request(
        DeletionTarget(runner.organization_id, "definition", definition.id), user
    )
    service = RunnerService(sio_server=AsyncMock())
    for _ in range(2):
        Progress.tick()
        row = ImageDeletionRequest.objects.get(pk=plan["id"])
        task_id = list(row.children.values())[-1]
        # Dict ordering isn't execution order; find the live task.
        task_id = str(dispatched().exclude(status="completed").get().id)
        finish_deletion(service, runner, task_id)
        remaining = list(ImageInstance.objects.exclude(status="deleted"))
        observe(runner, [resource(i) for i in remaining])
    Progress.tick()
    job.refresh_from_db()
    definition.refresh_from_db()
    assert job.status == definition.status == "deleted"
    global_recipe = ImageDefinition.objects.create(name="global")
    with pytest.raises(NotFoundError):
        Repo.request(
            DeletionTarget(runner.organization_id, "definition", global_recipe.id), user
        )


def test_runner_finished_failures_bounded_but_unknown_never_retry(runner, user):
    base = published_image(runner, user)
    observe(runner, [resource(base)])
    plan = request_deletion(runner, user, base)
    service = RunnerService(sio_server=AsyncMock())
    for _attempt in range(3):
        Progress.tick()
        task = dispatched().exclude(status="failed").get()
        command = LifecycleCommand.objects.get(task=task)
        data = {
            **command.payload,
            "operation_id": str(task.id),
            "runner_id": str(runner.id),
            "target": command.target,
            "attempt": command.attempt,
            "error": "Runtime refused removal",
        }
        assert apply_result(
            service, str(runner.id), "image_instance:delete_failed", data
        )
        Progress.tick()
        observe(runner, [resource(base)])
    Progress.tick()
    assert ImageDeletionRequest.objects.get(pk=plan["id"]).phase == "failed"
    assert dispatched().count() == 3


def test_changed_graph_withheld_before_outbox_emission(runner, user):
    base = published_image(runner, user)
    observe(runner, [resource(base)])
    plan = request_deletion(runner, user, base, True)
    Progress.tick()
    task = dispatched().get()
    ws = create_workspace(
        runner=runner, created_by=user, name="new dep", base_image_instance=base
    )
    observe(runner, [resource(base), resource(ws, [base.runner_ref])])
    assert not Progress.delivery_allowed(task.id)
    assert (
        ImageDeletionRequest.objects.get(pk=plan["id"]).phase
        == "reconfirmation_required"
    )
