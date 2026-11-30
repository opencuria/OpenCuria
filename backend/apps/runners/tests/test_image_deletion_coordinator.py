"""Durable deletion contract: exact graph, retirement, evidence and bottom-up order."""

import uuid
from datetime import timedelta
from unittest.mock import AsyncMock

import pytest
from django.utils import timezone

from apps.organizations.models import Membership, Organization
from apps.runners.enums import TaskType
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
from apps.runners.repositories.inventory import InventoryRepository
from apps.runners.services import RunnerService
from apps.runners.services.deletion import DeletionService
from apps.runners.services.operation_results import apply_result
from apps.runners.tests.conftest import has_busy_agent
from apps.runners.tests.factories import (
    build_version_fields,
    capture_version_fields,
    create_workspace,
)
from common.exceptions import AuthenticationError, ConflictError, NotFoundError

pytestmark = pytest.mark.django_db(transaction=True)


def image(runner, user, name="base", **kw):
    """A published capture, or a build of ``build_job``, with its creating task."""
    if "build_job" in kw:
        identity = build_version_fields(runner, build_job=kw.pop("build_job"))
        task_type = TaskType.BUILD_IMAGE
    elif "captured_image" in kw:
        identity = {}
        task_type = TaskType.CREATE_IMAGE_ARTIFACT
    else:
        identity = capture_version_fields(runner, user)
        task_type = TaskType.CREATE_IMAGE_ARTIFACT
    if "creating_task" not in kw:
        kw["creating_task"] = Task.objects.create(
            runner=runner, type=task_type, status="completed"
        )
    return ImageInstance.objects.create(
        **{
            "runner": runner,
            "created_by": user,
            "name": name,
            "runner_ref": "/images/" + name,
            **identity,
            **kw,
        }
    )


def superseded(runner, user, name="base"):
    """A captured version that a newer one replaced as its line's latest."""
    old = image(runner, user, name)
    image(runner, user, name + "-v2", captured_image=old.captured_image, generation=2)
    return old


def dispatched():
    """Runner tasks other than the ones that created the test images."""
    return Task.objects.exclude(pk__in=ImageInstance.objects.values("creating_task_id"))


def resource(obj, dependencies=()):
    if isinstance(obj, ImageInstance):
        # The runner's manifest names the version and its creating operation.
        return {
            "resource_id": obj.runner_ref,
            "kind": "image",
            "managed": True,
            "state": "ready",
            "metadata": {
                "artifact_id": str(obj.id),
                "operation_id": str(obj.creating_task_id),
            },
            "dependencies": list(dependencies),
        }
    return {
        "resource_id": "/workspaces/" + str(obj.id),
        "kind": "workspace",
        "managed": True,
        "state": obj.status,
        "metadata": {"workspace_id": str(obj.id)},
        "dependencies": list(dependencies),
    }


def observe(runner, resources, complete=True):
    previous = InventorySnapshot.objects.filter(runner=runner).order_by("-id").first()
    payload = {
        "schema_version": 1,
        "inventory_epoch": str(previous.epoch) if previous else str(uuid.uuid4()),
        "inventory_sequence": previous.sequence + 1 if previous else 1,
        "complete": complete,
        "runtimes": [
            {
                "collected_at": timezone.now().isoformat(),
                "complete": complete,
                "resources": resources if runtime == "qemu" else [],
            }
            for runtime in ["qemu"]
        ],
    }
    assert InventoryRepository.record(str(runner.id), runner.sid, payload)


def request(runner, user, root, force=False):
    graph = Repo.preview(runner.organization_id, "image", root.id)
    return Repo.request(
        runner.organization_id,
        user,
        "image",
        root.id,
        "force" if force else "deferred",
        graph["fingerprint"] if force else "",
    )


def finish(service, runner, task_id):
    command = LifecycleCommand.objects.get(task_id=task_id)
    payload = dict(command.payload)
    payload["result"] = "deleted"
    data = {
        **payload,
        "operation_id": str(task_id),
        "attempt": command.attempt,
        "target": command.target,
        "runner_id": str(runner.id),
    }
    event = (
        "workspace:removed" if command.task.workspace_id else "image_artifact:deleted"
    )
    assert apply_result(service, str(runner.id), event, data)


@pytest.mark.parametrize("complete", [False, True])
def test_only_complete_physical_cycle_requires_admin_repair(runner, user, complete):
    """Incomplete evidence waits; a proven cycle admits no deletion effects."""
    base = image(runner, user)
    dependent = image(runner, user, "dependent")
    observe(
        runner,
        [
            resource(base, [dependent.runner_ref]),
            resource(dependent, [base.runner_ref]),
        ],
        complete=complete,
    )
    plan = request(runner, user, base, force=complete)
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
    base = image(runner, user)
    dependent = image(runner, user, "dependent")
    observe(
        runner,
        [
            resource(base, [dependent.runner_ref]),
            resource(dependent, [base.runner_ref]),
        ],
    )
    plan = request(runner, user, base, force=True)
    Progress.tick()
    assert ImageDeletionRequest.objects.get(pk=plan["id"]).phase == "attention_required"
    observe(runner, [resource(base), resource(dependent, [base.runner_ref])])
    Progress.tick()
    assert (
        ImageDeletionRequest.objects.get(pk=plan["id"]).phase
        == "reconfirmation_required"
    )
    assert not dispatched().exists()
    request(runner, user, base, force=True)
    Progress.tick()
    row = ImageDeletionRequest.objects.get(pk=plan["id"])
    assert row.phase == "executing"
    assert list(row.children) == ["image:" + str(dependent.id)]


def test_confirmed_success_without_tombstone_requires_repair_not_guessed_deletion(
    runner, user
):
    base = image(runner, user)
    observe(runner, [resource(base)])
    plan = request(runner, user, base, force=True)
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
    base = image(runner, user)
    w1 = create_workspace(
        runner=runner,
        created_by=user,
        name="w1",
        status="stopped",
        base_image_instance=base,
    )
    capture = image(runner, user, "dependent", origin_workspace=w1)
    independent = image(runner, user, "independent", origin_workspace=w1)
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
    preview = Repo.preview(runner.organization_id, "image", base.id)
    assert preview["counts"] == {"images": 2, "workspaces": 2}
    assert str(independent.id) not in [i["id"] for i in preview["images"]]
    base.refresh_from_db()
    assert base.status == "ready" and not dispatched().exists()
    plan = request(runner, user, base, True)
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
        assert command.payload.get("image_artifact_id", str(obj.id)) == (
            obj.runner_ref if isinstance(obj, ImageInstance) else str(obj.id)
        )
        with pytest.raises(ConflictError, match="no undo"):
            Repo.cancel(runner.organization_id, row.id)
        Progress.tick()
        assert dispatched().count() == len(row.children)
        finish(service, runner, task_id)
        Progress.tick()
        assert ImageDeletionRequest.objects.get(pk=row.id).phase == "waiting_inventory"
        actual = [r for r in actual if r["resource_id"] != resource(obj)["resource_id"]]
        observe(runner, actual)
    Progress.tick()
    assert ImageDeletionRequest.objects.get(pk=plan["id"]).phase == "completed"
    independent.refresh_from_db()
    assert independent.status == "ready"
    assert Workspace.objects.filter(pk__in=[w1.id, w2.id]).count() == 2


def test_cancel_retirement_and_changed_preview(runner, user):
    base = image(runner, user)
    observe(runner, [resource(base)])
    preview = Repo.preview(runner.organization_id, "image", base.id)
    # Refreshing timestamps/sequences alone must not change fingerprint.
    observe(runner, [resource(base)])
    assert (
        Repo.preview(runner.organization_id, "image", base.id)["fingerprint"]
        == preview["fingerprint"]
    )
    plan = request(runner, user, base, True)
    base.refresh_from_db()
    assert base.status == "pending_deletion"
    assert Repo.cancel(runner.organization_id, plan["id"])["phase"] == "cancelled"
    base.refresh_from_db()
    assert base.status == "ready"
    plan = request(runner, user, base, True)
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
            runner.organization_id,
            user,
            "image",
            base.id,
            "force",
            preview["fingerprint"],
        )
    fresh = Repo.preview(runner.organization_id, "image", base.id)
    Repo.request(
        runner.organization_id, user, "image", base.id, "force", fresh["fingerprint"]
    )
    Progress.tick()
    assert dispatched().get().workspace_id == ws.id


@pytest.mark.parametrize(
    "status", ["running", "stopped", "deleting", "pending_deletion"]
)
def test_deferred_waits_for_every_pin_and_auto_advances(runner, user, status):
    base = image(runner, user)
    ws = create_workspace(
        runner=runner,
        created_by=user,
        name="pin",
        base_image_instance=base,
        status=status,
    )
    observe(runner, [resource(base), resource(ws, [base.runner_ref])])
    plan = request(runner, user, base)
    Progress.tick()
    assert ImageDeletionRequest.objects.get(pk=plan["id"]).phase == "waiting_dependency"
    assert not dispatched().exists()
    Workspace.objects.filter(pk=ws.id).update(status="deleted")
    observe(runner, [resource(base)])
    Progress.tick()
    assert LifecycleCommand.objects.get().target == str(base.id)


@pytest.mark.parametrize("bad", ["partial", "stale", "foreign", "unknown", "missing"])
def test_bad_evidence_blocks_even_force(runner, user, bad):
    base = image(runner, user)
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
    graph = Repo.preview(runner.organization_id, "image", base.id)
    assert graph["blockers"]
    with pytest.raises(ConflictError):
        Repo.request(
            runner.organization_id,
            user,
            "image",
            base.id,
            "force",
            graph["fingerprint"],
        )
    request(runner, user, base)
    Progress.tick()
    assert not dispatched().exists()


def test_owner_admin_crossorg_auth(runner, user):
    service = DeletionService()
    base = superseded(runner, user)
    Membership.objects.create(
        user=user, organization=runner.organization, role="member"
    )
    assert service.request(user, runner.organization_id, "image", base.id)["can_cancel"]
    with pytest.raises(AuthenticationError):
        service.preview(user, runner.organization_id, "image", base.id)
    base.created_by = None
    base.save(update_fields=["created_by"])
    with pytest.raises(AuthenticationError):
        service.request(user, runner.organization_id, "image", base.id)
    Membership.objects.filter(user=user).update(role="admin")
    assert service.request(user, runner.organization_id, "image", base.id)
    other = Organization.objects.create(name="other", slug="delete-other")
    Membership.objects.create(user=user, organization=other, role="admin")
    with pytest.raises(NotFoundError):
        service.request(user, other.id, "image", base.id)


@pytest.mark.asyncio
async def test_offline_restart_worker_no_http(runner, user):
    from apps.runners.services.recovery import RecoveryService

    base = image(runner, user)
    runner.status = "offline"
    runner.save()
    plan = request(runner, user, base)
    await RecoveryService().tick(AsyncMock())
    assert ImageDeletionRequest.objects.get(pk=plan["id"]).phase == "waiting_offline"
    assert not dispatched().exists()
    runner.status = "online"
    runner.save()
    observe(runner, [resource(base)])
    transport = AsyncMock()
    await RecoveryService().tick(transport)
    assert transport.emit.await_args.args[0] == "task:delete_image_artifact"
    assert transport.emit.await_args.args[1]["target"] == str(base.id)


def test_assignment_all_generations_retired(runner, user):
    definition = ImageDefinition.objects.create(
        organization=runner.organization, name="recipe"
    )
    job = ImageBuildJob.objects.create(runner=runner, image_definition=definition)
    a = image(runner, user, "a", build_job=job)
    b = image(runner, user, "b", build_job=job)
    observe(runner, [resource(a), resource(b)])
    plan = Repo.request(runner.organization_id, user, "assignment", job.id)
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
    failed = image(
        runner, user, "failed", build_job=job, status="failed", creating_task=build
    )
    return job, failed


def test_failed_build_without_artifact_is_removed_through_the_runner(runner, user):
    """An issued build that failed never blocks deletion; the runner confirms."""
    job, failed = _failed_build(runner, user, "failed")
    observe(runner, [])
    assert Repo.preview(runner.organization_id, "assignment", job.id)["blockers"] == []
    plan = Repo.request(runner.organization_id, user, "assignment", job.id)

    Progress.tick()

    row = ImageDeletionRequest.objects.get(pk=plan["id"])
    task_id = row.children["image:" + str(failed.id)]
    command = LifecycleCommand.objects.get(task_id=task_id)
    assert command.payload["image_artifact_id"] == failed.runner_ref
    finish(RunnerService(sio_server=AsyncMock()), runner, task_id)
    observe(runner, [])
    Progress.tick()
    failed.refresh_from_db()
    assert failed.status == "deleted"
    assert ImageDeletionRequest.objects.get(pk=row.id).phase == "completed"


def test_missing_artifact_of_a_running_build_still_blocks(runner, user):
    """While the build task may still publish, absence proves nothing."""
    job, failed = _failed_build(runner, user, "in_progress")
    observe(runner, [])

    graph = Repo.preview(runner.organization_id, "assignment", job.id)

    assert "missing_image:" + str(failed.id) in graph["blockers"]


def test_retirement_blocks_clone_and_capture(runner, user):
    from apps.runners.repositories.image_generations import ImageGenerationRepository
    from apps.runners.services.capture import CaptureService

    base = image(runner, user)
    ws = create_workspace(
        runner=runner,
        created_by=user,
        name="source",
        status="stopped",
        base_image_instance=base,
        credentials_present=False,
    )
    request(runner, user, base)
    from django.db import transaction

    with transaction.atomic(), pytest.raises(ConflictError, match="ready"):
        ImageGenerationRepository.validate_selection(base.id)
    with pytest.raises(ConflictError, match="retired"):
        CaptureService.allocate(ws.id, "new capture", has_busy_agent=has_busy_agent)


def test_false_and_stale_task_success_fenced(runner, user):
    base = image(runner, user)
    observe(runner, [resource(base)])
    plan = request(runner, user, base)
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
        service, str(runner.id), "image_artifact:deleted", {**data, "target": "wrong"}
    )
    assert apply_result(service, str(runner.id), "image_artifact:deleted", data)
    Progress.tick()
    assert ImageDeletionRequest.objects.get(pk=row.id).phase == "waiting_inventory"
    Progress.tick()
    assert dispatched().count() == 1
    base.refresh_from_db()
    assert base.status != "deleted"


def test_no_ref_ready_is_not_proof_of_no_bytes(runner, user):
    base = image(runner, user)
    ImageInstance.objects.filter(pk=base.id).update(runner_ref="")
    observe(runner, [])
    request(runner, user, base)
    Progress.tick()
    base.refresh_from_db()
    assert base.status == "pending_deletion"
    assert not dispatched().exists()


def test_definition_own_assignments_and_global_readonly(runner, user):
    definition = ImageDefinition.objects.create(
        organization=runner.organization, name="all"
    )
    job = ImageBuildJob.objects.create(runner=runner, image_definition=definition)
    a = image(runner, user, "a", build_job=job)
    b = image(runner, user, "b", build_job=job)
    observe(runner, [resource(a), resource(b)])
    plan = Repo.request(runner.organization_id, user, "definition", definition.id)
    service = RunnerService(sio_server=AsyncMock())
    for _ in range(2):
        Progress.tick()
        row = ImageDeletionRequest.objects.get(pk=plan["id"])
        task_id = list(row.children.values())[-1]
        # Dict ordering isn't execution order; find the live task.
        task_id = str(dispatched().exclude(status="completed").get().id)
        finish(service, runner, task_id)
        remaining = list(ImageInstance.objects.exclude(status="deleted"))
        observe(runner, [resource(i) for i in remaining])
    Progress.tick()
    job.refresh_from_db()
    definition.refresh_from_db()
    assert job.status == definition.status == "deleted"
    global_recipe = ImageDefinition.objects.create(name="global")
    with pytest.raises(NotFoundError):
        Repo.request(runner.organization_id, user, "definition", global_recipe.id)


def test_runner_finished_failures_bounded_but_unknown_never_retry(runner, user):
    base = image(runner, user)
    observe(runner, [resource(base)])
    plan = request(runner, user, base)
    service = RunnerService(sio_server=AsyncMock())
    for attempt in range(3):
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
            service, str(runner.id), "image_artifact:delete_failed", data
        )
        Progress.tick()
        observe(runner, [resource(base)])
    Progress.tick()
    assert ImageDeletionRequest.objects.get(pk=plan["id"]).phase == "failed"
    assert dispatched().count() == 3


def test_real_qemu_domain_and_disk_join(runner, user):
    base = image(runner, user)
    ws = create_workspace(
        runner=runner,
        created_by=user,
        name="vm",
        status="stopped",
        base_image_instance=base,
    )
    domain = resource(ws, ["/disks/vm.qcow2"])
    disk = {
        "resource_id": "/disks/vm.qcow2",
        "kind": "disk",
        "managed": True,
        "state": "observed",
        "metadata": {"workspace_id": str(ws.id)},
        "dependencies": [base.runner_ref],
    }
    observe(runner, [resource(base), domain, disk])
    preview = Repo.preview(runner.organization_id, "image", base.id)
    assert not preview["blockers"]
    assert preview["counts"] == {"images": 1, "workspaces": 1}
    request(runner, user, base, True)
    Progress.tick()
    assert dispatched().get().workspace_id == ws.id
    finish(RunnerService(sio_server=AsyncMock()), runner, dispatched().get().id)
    observe(runner, [resource(base)])
    Progress.tick()
    assert dispatched().filter(type="delete_image").count() == 1


def test_changed_graph_withheld_before_outbox_emission(runner, user):
    base = image(runner, user)
    observe(runner, [resource(base)])
    plan = request(runner, user, base, True)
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


def test_rest_contract_and_owner_force_denial(runner, user):
    import json

    from django.test import Client

    from apps.accounts.models import APIKey, APIKeyPermission
    from common.utils import generate_api_token, hash_token

    base = superseded(runner, user)
    observe(runner, [resource(base)])
    membership = Membership.objects.create(
        user=user, organization=runner.organization, role="member"
    )
    token = generate_api_token()
    APIKey.objects.create(
        user=user,
        name="delete-contract",
        key_hash=hash_token(token),
        key_prefix=token[:12],
        permissions=[APIKeyPermission.IMAGES_DELETE.value],
    )
    client = Client(
        HTTP_X_API_KEY=token, HTTP_X_ORGANIZATION_ID=str(runner.organization_id)
    )
    payload = {"target_type": "image", "target_id": str(base.id)}
    response = client.post(
        "/api/v1/image-artifacts/deletions/preview/",
        json.dumps(payload),
        content_type="application/json",
    )
    assert response.status_code == 403
    membership.role = "admin"
    membership.save()
    preview = client.post(
        "/api/v1/image-artifacts/deletions/preview/",
        json.dumps(payload),
        content_type="application/json",
    )
    assert preview.status_code == 200
    response = client.post(
        "/api/v1/image-artifacts/deletions/",
        json.dumps(payload),
        content_type="application/json",
    )
    assert response.status_code == 200
    row = response.json()
    assert row["can_cancel"] and row["phase"] == "waiting_inventory"
    assert client.get("/api/v1/image-artifacts/deletions/").json()[0]["id"] == row["id"]
    assert (
        client.post(
            "/api/v1/image-artifacts/deletions/" + row["id"] + "/cancel/"
        ).json()["phase"]
        == "cancelled"
    )


def test_reconfirmation_new_leaves_preserves_prepared_task(runner, user):
    base = image(runner, user)
    observe(runner, [resource(base)])
    request(runner, user, base, True)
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
    fresh = Repo.preview(runner.organization_id, "image", base.id)
    Repo.request(
        runner.organization_id, user, "image", base.id, "force", fresh["fingerprint"]
    )
    Progress.tick()
    assert dispatched().count() == 2
    child = dispatched().get(workspace=ws)
    assert not Progress.delivery_allowed(original.id)
    assert Progress.delivery_allowed(child.id)
    finish(RunnerService(sio_server=AsyncMock()), runner, child.id)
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
            task_id=task.id,
            build_job_id=job.id,
            runner_id=runner.id,
            runner_ref=first.runner_ref,
        )
        old_default = first.id
        job, latest, task = allocate()
    else:
        latest = first
    identity = {"assignment": job.id, "definition": definition.id, "image": latest.id}[
        target
    ]
    plan = Repo.request(runner.organization_id, user, target, identity)
    assert Generations.finish(
        task_id=task.id,
        build_job_id=job.id,
        runner_id=runner.id,
        runner_ref=latest.runner_ref,
        error="failed" if failed else None,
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
        runner.organization_id,
        user,
        target,
        job.id if target == "assignment" else definition.id,
    )
    assert Generations.finish(
        task_id=task.id,
        build_job_id=job.id,
        runner_id=runner.id,
        runner_ref=latest.runner_ref,
        error="failed" if failed else None,
    )
    Repo.cancel(runner.organization_id, plan["id"])
    job.refresh_from_db()
    assert job.status == "deactivated"
    assert job.current_generation_id == (None if failed else latest.id)
    assert Generations.finish(
        task_id=old_task.id,
        build_job_id=job.id,
        runner_id=runner.id,
        runner_ref=older.runner_ref,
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
        runner.organization_id,
        user,
        target,
        job.id if target == "assignment" else definition.id,
    )
    Repo.cancel(runner.organization_id, plan["id"])
    separate = Repo.request(runner.organization_id, user, "image", latest.id)
    assert Generations.finish(
        task_id=task.id,
        build_job_id=job.id,
        runner_id=runner.id,
        runner_ref=latest.runner_ref,
    )
    # Replaying cancellation must not undo the independent retirement.
    Repo.cancel(runner.organization_id, plan["id"])
    job.refresh_from_db()
    assert job.current_generation_id is None
    assert Generations.finish(
        task_id=old_task.id,
        build_job_id=job.id,
        runner_id=runner.id,
        runner_ref=older.runner_ref,
    )
    job.refresh_from_db()
    assert job.current_generation_id is None
    Repo.cancel(runner.organization_id, separate["id"])
    job.refresh_from_db()
    assert job.current_generation_id == latest.id


def test_force_real_qcow_overlay_domain_and_cloud_init(runner, user, tmp_path):
    """Feed actual runner discovery to policy, not a hand-written blank VM graph."""
    import json
    import subprocess
    from pathlib import Path

    root = Path(__file__).resolve().parents[4]
    runner_dir = root / "runner"
    if not (runner_dir / ".venv/bin/python").exists():
        pytest.skip("Requires runner environment and qemu-img")
    # Unpublished until the runner reports where it stored the version.
    base = image(runner, user, "published", runner_ref="")
    ws = create_workspace(
        runner=runner,
        created_by=user,
        name="full VM",
        status="stopped",
        base_image_instance=base,
    )
    output = tmp_path / "scan.json"
    # Only libvirt is mocked: qemu-img creates/inspects the base and overlay.
    code = """
import asyncio, json, sys
from pathlib import Path
from dataclasses import asdict
from tests.qemu.test_storage import cloud_init_domain
from tests.support.qemu import make_runtime, qcow
async def run():
    r = make_runtime(Path(sys.argv[1]))
    base = r._snapshot_dir / 'published.qcow2'
    source = r._disk_dir / 'source.qcow2'
    qcow(source)
    await r._publish_image(source, base, {
        'artifact_id': sys.argv[2], 'operation_id': sys.argv[5]
    })
    source.unlink()
    disk = r._disk_path(sys.argv[3])
    qcow(disk, base)
    cloud_init_domain(r, sys.argv[3], disk)
    scan = await r.inventory()
    assert scan.complete, scan.errors
    Path(sys.argv[4]).write_text(json.dumps(asdict(scan)))
asyncio.run(run())
"""
    subprocess.run(
        [
            str(runner_dir / ".venv/bin/python"),
            "-c",
            code,
            str(tmp_path),
            str(base.id),
            str(ws.id),
            str(output),
            str(base.creating_task_id),
        ],
        cwd=runner_dir,
        check=True,
        capture_output=True,
    )
    scan = json.loads(output.read_text())
    base.runner_ref = str(tmp_path / "snapshots/published.qcow2")
    base.save(update_fields=["runner_ref"])
    observe(runner, scan["resources"])
    graph = Repo.preview(runner.organization_id, "image", base.id)
    assert not graph["blockers"]
    assert graph["counts"] == {"images": 1, "workspaces": 1}
    assert len(graph["resources"]) == 4  # image -> overlay -> domain + seed
    plan = request(runner, user, base, True)
    Progress.tick()
    row = ImageDeletionRequest.objects.get(pk=plan["id"])
    assert list(row.children) == ["workspace:" + str(ws.id)]
    assert Progress.delivery_allowed(next(iter(row.children.values())))


def test_deletion_views_name_workspaces_for_their_owner_only(runner, user):
    """Admins review other users' workspaces by owner label, never by name."""
    import json

    from django.contrib.auth import get_user_model

    admin = get_user_model().objects.create_user(
        email=f"deletion-admin-{uuid.uuid4().hex[:6]}@example.com",
        password="secret",
        first_name="Ada",
        last_name="Admin",
    )
    Membership.objects.create(
        user=admin, organization=runner.organization, role="admin"
    )
    Membership.objects.create(
        user=user, organization=runner.organization, role="member"
    )
    base = superseded(runner, admin)
    private = create_workspace(
        runner=runner,
        created_by=user,
        name="secret-project",
        status="stopped",
        base_image_instance=base,
    )
    own = create_workspace(
        runner=runner,
        created_by=admin,
        name="admin-box",
        status="stopped",
        base_image_instance=base,
    )
    observe(
        runner,
        [
            resource(base),
            resource(private, [base.runner_ref]),
            resource(own, [base.runner_ref]),
        ],
    )
    service = DeletionService()

    preview = service.preview(admin, runner.organization_id, "image", base.id)

    names = {w["id"]: w["name"] for w in preview["workspaces"]}
    assert names == {str(private.id): "", str(own.id): "admin-box"}
    labels = {w["id"]: w["owner_label"] for w in preview["workspaces"]}
    assert labels[str(own.id)] == "Ada Admin"
    assert "@" not in labels[str(private.id)]
    # Presentation never changes the structural approval.
    assert (
        preview["fingerprint"]
        == Repo.preview(runner.organization_id, "image", base.id)["fingerprint"]
    )
    service.request(admin, runner.organization_id, "image", base.id)
    listed = json.dumps(service.list(admin, runner.organization_id), default=str)
    assert "secret-project" not in listed and "admin-box" in listed
