"""Physical inventory is authenticated evidence, not inferred DB state."""

import uuid
from datetime import timedelta

import pytest
from django.utils import timezone

from apps.runners.models.inventory import (
    InventoryEdge,
    InventorySnapshot,
)
from apps.runners.repositories.inventory import InventoryRepository
from apps.runners.services.inventory_inspection import InventoryInspectionService
from tests.apps.runners.factories import build_version_fields, capture_version_fields
from tests.apps.runners.support.workflows import scan

pytestmark = pytest.mark.django_db


def test_sequence_session_and_partial_retention(runner):
    payload = scan(
        resources=[
            {
                "resource_id": "image",
                "kind": "image",
                "managed": True,
                "dependencies": ["unknown-base"],
            }
        ]
    )
    assert InventoryRepository.record(str(runner.id), runner.sid, payload)
    assert not InventoryRepository.record(str(runner.id), runner.sid, payload)
    assert not InventoryRepository.record(str(runner.id), "old-sid", scan())
    assert not InventoryRepository.record(str(runner.id), runner.sid, scan())
    assert InventoryEdge.objects.filter(target__kind="unknown").count() == 1
    partial = scan(2, False, payload["inventory_epoch"])
    assert InventoryRepository.record(str(runner.id), runner.sid, partial)
    detail = InventoryInspectionService.inspect(runner)
    assert not detail.latest_complete
    assert not detail.runtimes[0].fresh
    assert len(detail.runtimes[0].resources) == 2
    assert detail.runtimes[0].resources[0].logical_bytes is None
    diagnostics = detail.runtimes[0].diagnostics
    assert diagnostics is not None
    assert diagnostics.errors == ["inspection failed"]
    InventorySnapshot.objects.update(received_at=timezone.now() - timedelta(minutes=6))
    assert not InventoryInspectionService.inspect(runner).runtimes[0].fresh


def test_malformed_snapshot_transaction_rolls_back(runner):
    payload = scan(
        resources=[
            {
                "resource_id": "bad",
                "kind": "image",
                "managed": True,
                "logical_bytes": -1,
            }
        ]
    )
    assert not InventoryRepository.record(str(runner.id), runner.sid, payload)
    assert InventorySnapshot.objects.count() == 0


def test_scan_with_non_text_runtime_errors_is_rejected(runner):
    """Runtime errors are stored and served as text; anything else is malformed."""
    payload = scan()
    payload["runtimes"][0]["errors"] = ["disk unreadable", 7]
    assert not InventoryRepository.record(str(runner.id), runner.sid, payload)
    assert InventorySnapshot.objects.count() == 0
    assert InventoryRepository.record(str(runner.id), runner.sid, scan())


@pytest.mark.parametrize(
    "field",
    [
        {"managed": "true"},
        {"managed": 1},
        {"aliases": ["alias", 7]},
        {"aliases": "alias"},
        {"dependencies": [None]},
        {"metadata": ["not", "an", "object"]},
        {"metadata": "image"},
        {"logical_bytes": 1.5},
        {"logical_bytes": True},
    ],
)
def test_resources_with_mistyped_fields_reject_the_scan(runner, field):
    """Regression (BE-4 c9677a56c): nothing is coerced or stored half-parsed."""
    resource = {"resource_id": "r", "kind": "disk", "managed": True, **field}

    assert not InventoryRepository.record(
        str(runner.id), runner.sid, scan(resources=[resource])
    )
    assert InventorySnapshot.objects.count() == 0
    assert InventoryRepository.record(str(runner.id), runner.sid, scan())


def test_workspace_join_uses_actual_metadata(runner, workspace):
    payload = scan(
        resources=[
            {
                "resource_id": "domain",
                "kind": "workspace",
                "managed": True,
                "metadata": {"workspace_id": str(workspace.id)},
            }
        ]
    )
    assert InventoryRepository.record(str(runner.id), runner.sid, payload)
    observed = InventoryInspectionService.inspect(runner).runtimes[0].resources[0]
    assert observed.workspace is not None
    assert observed.workspace.id == str(workspace.id)
    assert observed.workspace.status == "running"


def test_storage_admin_authorization(runner, user, organization):
    from apps.organizations.models import Membership
    from apps.runners.services.storage import StorageService
    from common.exceptions import AuthenticationError, NotFoundError

    service = StorageService()
    with pytest.raises(NotFoundError):
        service.detail(user, organization.id, runner.id)
    Membership.objects.create(user=user, organization=organization, role="admin")
    membership = Membership.objects.get(user=user, organization=organization)
    membership.role = "member"
    membership.save()
    with pytest.raises(AuthenticationError):
        service.detail(user, organization.id, runner.id)
    membership.role = "admin"
    membership.save()
    assert service.detail(user, organization.id, runner.id).runner_id == str(runner.id)
    with pytest.raises(NotFoundError):
        service.detail(user, organization.id, uuid.uuid4())


def test_refresh_offline_durable_and_partial_does_not_fulfill(offline_runner):
    from apps.runners.models.inventory import InventoryRefresh

    InventoryRepository.request_refresh(offline_runner)
    assert InventoryRepository.refresh_candidates() == []
    offline_runner.status = "online"
    offline_runner.sid = "new-session"
    offline_runner.save()
    assert len(InventoryRepository.refresh_candidates()) == 1
    partial = scan(complete=False)
    assert InventoryRepository.record(str(offline_runner.id), "new-session", partial)
    assert InventoryRefresh.objects.get(runner=offline_runner).fulfilled_at is None
    complete = scan(2, True, partial["inventory_epoch"])
    assert InventoryRepository.record(str(offline_runner.id), "new-session", complete)
    assert InventoryRefresh.objects.get(runner=offline_runner).fulfilled_at


@pytest.mark.asyncio
@pytest.mark.django_db(transaction=True)
async def test_worker_tick_delivers_refresh_without_http(runner):
    from unittest.mock import AsyncMock

    from apps.runners.services.recovery import RecoveryService

    InventoryRepository.request_refresh(runner)
    transport = AsyncMock()
    await RecoveryService().tick(transport)
    transport.emit.assert_awaited_once_with("inventory:refresh", {}, room=runner.sid)


def test_foreign_runner_hidden_from_admin(runner, user, organization):
    from apps.organizations.models import Membership, Organization
    from apps.runners.services.storage import StorageService
    from common.exceptions import NotFoundError

    other = Organization.objects.create(name="Other", slug="other-storage-test")
    Membership.objects.create(user=user, organization=other, role="admin")
    with pytest.raises(NotFoundError):
        StorageService().detail(user, other.id, runner.id)


def test_enriched_generation_db_pin_without_physical_observation(runner, workspace):
    from apps.runners.models.images import ImageInstance

    image = ImageInstance.objects.create(
        runner=runner,
        name="Historical base",
        origin_type="workspace_capture",
        origin_workspace=workspace,
        created_by=workspace.created_by,
        **capture_version_fields(runner, workspace.created_by),
        runner_ref="/cache/old.qcow2",
    )
    workspace.base_image_instance = image
    workspace.save(update_fields=["base_image_instance"])
    detail = InventoryInspectionService.inspect(runner)
    generation = detail.generations[0]
    assert generation.name == "Historical base"
    assert generation.observed_state == "unknown"
    assert generation.size_bytes is None
    assert generation.dependencies[0].name == workspace.name
    assert generation.dependencies[0].last_activity_at == workspace.last_activity_at
    assert "@" not in generation.dependencies[0].owner_label
    assert InventoryRepository.record(str(runner.id), runner.sid, scan())
    assert (
        InventoryInspectionService.inspect(runner).generations[0].observed_state
        == "missing"
    )
    runner.status = "offline"
    runner.save(update_fields=["status"])
    detail = InventoryInspectionService.inspect(runner)
    assert not detail.runner_online
    assert detail.generations[0].observed_state == "unknown"


def test_recursive_physical_consumers_and_logical_pins_ignore_provenance(
    runner, workspace
):
    from tests.apps.runners.support.workflows import published_image, resource

    root = published_image(runner, None, "root")
    child = published_image(runner, None, "child")
    unrelated = published_image(runner, None, "independent", origin_workspace=workspace)
    workspace.base_image_instance = child
    workspace.save(update_fields=["base_image_instance"])
    payload = scan(
        resources=[
            resource(root),
            resource(child, [root.runner_ref]),
            {**resource(unrelated), "provenance": root.runner_ref},
        ]
    )
    assert InventoryRepository.record(str(runner.id), runner.sid, payload)
    detail = InventoryInspectionService.inspect(runner)
    images = {i.id: i for i in detail.generations}
    assert images[str(root.id)].dependencies[0].id == str(workspace.id)
    assert images[str(unrelated.id)].dependencies == []


@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize("state", ["running", "stopped", "unknown"])
def test_workspace_state_authority_not_disk_order(runner, workspace, reverse, state):
    from apps.runners.models.images import ImageInstance
    from tests.apps.runners.support.workflows import observe

    image = ImageInstance.objects.create(
        runner=runner,
        name="base",
        runner_ref="base",
        **capture_version_fields(runner, None),
    )
    workspace.base_image_instance = image
    workspace.save()
    resources = [
        {
            "resource_id": "disk",
            "kind": "disk",
            "managed": True,
            "state": "observed",
            "metadata": {"workspace_id": str(workspace.id)},
            "dependencies": ["base"],
        },
        {
            "resource_id": "domain",
            "kind": "workspace",
            "managed": True,
            "state": state,
            "metadata": {"workspace_id": str(workspace.id)},
            "dependencies": ["disk"],
        },
        {"resource_id": "base", "kind": "image", "managed": True, "state": "ready"},
    ]
    observe(runner, list(reversed(resources)) if reverse else resources)
    detail = InventoryInspectionService.inspect(runner)
    assert detail.generations[0].dependencies[0].observed_state == state
    # Partial scans retain last confirmed state without claiming freshness.
    observe(runner, [], complete=False)
    detail = InventoryInspectionService.inspect(runner)
    assert detail.generations[0].dependencies[0].observed_state == state
    assert not detail.runtimes[0].fresh
    # Disk-only ownership still links dependents but never supplies runtime state.
    observe(runner, [r for r in resources if r["kind"] != "workspace"])
    assert (
        InventoryInspectionService.inspect(runner)
        .generations[0]
        .dependencies[0]
        .observed_state
        == "unknown"
    )


@pytest.mark.parametrize(
    ("assignment_status", "image_status", "expected"),
    [
        ("active", "ready", True),
        ("active", "deleted", False),
        ("deleted", "ready", False),
        ("deactivated", "ready", False),
    ],
)
def test_current_pointer_is_not_default_after_retirement(
    runner, assignment_status, image_status, expected
):
    from apps.runners.models.images import (
        ImageBuildJob,
        ImageDefinition,
        ImageInstance,
    )

    definition = ImageDefinition.objects.create(
        name="recipe", organization=runner.organization
    )
    job = ImageBuildJob.objects.create(
        runner=runner, image_definition=definition, status=assignment_status
    )
    image = ImageInstance.objects.create(
        runner=runner,
        name="base",
        runner_ref="base",
        **build_version_fields(runner, build_job=job),
        status=image_status,
    )
    job.current_generation = image
    job.save()
    generation = InventoryInspectionService.inspect(runner).generations[0]
    assert generation.is_current is expected


def test_shared_physical_alias_is_unverified_not_missing(runner):
    from apps.runners.models.images import ImageInstance
    from apps.runners.models.inventory import InventoryResource

    image = ImageInstance.objects.create(
        runner=runner,
        name="Base",
        **capture_version_fields(runner, None),
        runner_ref="/base.qcow2",
    )
    payload = scan(
        resources=[
            {
                "resource_id": path,
                "aliases": [image.runner_ref],
                "kind": "disk",
                "managed": True,
                "state": "unknown",
            }
            for path in ["/one/base.qcow2", "/two/base.qcow2"]
        ]
    )
    assert InventoryRepository.record(str(runner.id), runner.sid, payload)
    assert not InventoryResource.objects.filter(image=image).exists()
    assert (
        InventoryInspectionService.inspect(runner).generations[0].observed_state
        == "unknown"
    )


@pytest.mark.parametrize("operation_matches", [False, True])
def test_qemu_uuid_manifest_requires_instance_and_operation(runner, operation_matches):
    from apps.runners.models.images import ImageInstance
    from apps.runners.models.workspaces import Task

    task = Task.objects.create(runner=runner, type="build_image")
    image = ImageInstance.objects.create(
        runner=runner,
        name="New",
        runner_ref="/base.qcow2",
        creating_task=task,
        **capture_version_fields(runner, None, "New"),
    )
    payload = scan(
        resources=[
            {
                "resource_id": image.runner_ref,
                "kind": "image",
                "managed": True,
                "state": "ready",
                "metadata": {
                    "image_instance_id": str(image.id),
                    "operation_id": str(task.id)
                    if operation_matches
                    else str(uuid.uuid4()),
                },
            }
        ]
    )
    assert InventoryRepository.record(str(runner.id), runner.sid, payload)
    generation = InventoryInspectionService.inspect(runner).generations[0]
    assert generation.observed_state == ("ready" if operation_matches else "unknown")


def test_shared_database_reference_cannot_guess_identity(runner):
    from apps.runners.models.images import ImageInstance
    from apps.runners.models.inventory import InventoryResource

    for name in ["one", "two"]:
        ImageInstance.objects.create(
            runner=runner,
            name=name,
            **capture_version_fields(runner, None),
            runner_ref="/base.qcow2",
        )
    assert InventoryRepository.record(
        str(runner.id),
        runner.sid,
        scan(
            resources=[
                {
                    "resource_id": "/base.qcow2",
                    "kind": "disk",
                    "managed": True,
                    "state": "unknown",
                }
            ]
        ),
    )
    assert not InventoryResource.objects.filter(image__isnull=False).exists()
    assert all(
        g.observed_state == "unknown"
        for g in InventoryInspectionService.inspect(runner).generations
    )


def test_unpublished_capture_without_reference_is_not_missing(runner):
    from apps.runners.models.images import ImageInstance

    ImageInstance.objects.create(
        runner=runner,
        name="Failed capture",
        status="failed",
        runner_ref="",
        **capture_version_fields(runner, None, "Failed capture"),
    )
    assert InventoryRepository.record(str(runner.id), runner.sid, scan())
    assert (
        InventoryInspectionService.inspect(runner).generations[0].observed_state
        == "not_published"
    )


@pytest.mark.parametrize(
    "identity",
    [
        None,
        {"filesystem_id": "123", "file_identity": "123:456"},
        {"filesystem_id": 123, "file_identity": [456]},
    ],
)
def test_sanitized_storage_identity_serialization(runner, workspace, identity):

    metadata = {
        "workspace_id": str(workspace.id),
        "private_recipe": "secret",
        **(identity or {}),
    }
    assert InventoryRepository.record(
        str(runner.id),
        runner.sid,
        scan(
            resources=[
                {
                    "resource_id": "disk",
                    "kind": "disk",
                    "managed": True,
                    "metadata": metadata,
                }
            ]
        ),
    )
    detail = InventoryInspectionService.inspect(runner)
    for runtime in detail.runtimes:
        observed = runtime.resources[0].model_dump(mode="json")
        assert observed["filesystem_id"] == (
            "123" if identity and isinstance(identity["filesystem_id"], str) else None
        )
        assert observed["file_identity"] == (
            "123:456"
            if identity and isinstance(identity["file_identity"], str)
            else None
        )
        assert observed["workspace"]["base_image_instance_id"] == str(
            workspace.base_image_instance_id
        )
        assert "metadata" not in observed
        assert "private_recipe" not in observed
        assert "secret" not in str(observed)
        assert observed["allocated_bytes"] is None


def test_exact_base_pin_serialized_without_physical_base(runner, workspace):
    from apps.runners.models.images import ImageInstance

    image = ImageInstance.objects.create(
        runner=runner,
        name="Orphan base",
        runner_ref="",
        **capture_version_fields(runner, None, "Orphan base"),
    )
    workspace.base_image_instance = image
    workspace.save(update_fields=["base_image_instance"])
    assert InventoryRepository.record(
        str(runner.id),
        runner.sid,
        scan(
            resources=[
                {
                    "resource_id": "domain",
                    "kind": "workspace",
                    "managed": True,
                    "metadata": {"workspace_id": str(workspace.id)},
                }
            ]
        ),
    )
    detail = InventoryInspectionService.inspect(runner)
    generation = detail.generations[0].model_dump(mode="json")
    assert generation["dependencies"][0]["base_image_instance_id"] == str(image.id)
    for runtime in detail.runtimes:
        resource = runtime.resources[0].model_dump(mode="json")
        assert resource["workspace"]["base_image_instance_id"] == str(image.id)


def test_only_the_newest_snapshots_and_last_complete_scan_are_kept(runner):
    """A runner's periodic scans never accumulate in the shared database."""
    from apps.runners.repositories.inventory import KEEP_SNAPSHOTS

    epoch = str(uuid.uuid4())
    assert InventoryRepository.record(str(runner.id), runner.sid, scan(1, True, epoch))
    complete = InventorySnapshot.objects.get()
    for sequence in range(2, KEEP_SNAPSHOTS + 7):
        partial = scan(sequence, False, epoch)
        assert InventoryRepository.record(str(runner.id), runner.sid, partial)

    kept = list(
        InventorySnapshot.objects.filter(runner=runner)
        .order_by("sequence")
        .values_list("sequence", flat=True)
    )
    newest = list(range(KEEP_SNAPSHOTS + 7 - KEEP_SNAPSHOTS, KEEP_SNAPSHOTS + 7))
    assert kept == [complete.sequence, *newest]
    assert InventoryInspectionService.inspect(runner).runtimes


@pytest.mark.parametrize(
    "oversize",
    ["resources", "errors", "filesystems", "aliases", "metadata"],
)
def test_oversized_scans_are_rejected(runner, oversize):
    from apps.runners.services import storage

    payload = scan(resources=[{"resource_id": "r", "kind": "disk", "managed": True}])
    runtime = payload["runtimes"][0]
    if oversize == "resources":
        runtime["resources"] = [
            {"resource_id": str(i), "kind": "disk", "managed": True}
            for i in range(storage.MAX_INVENTORY_RESOURCES + 1)
        ]
    elif oversize in {"errors", "filesystems"}:
        runtime[oversize] = ["x"] * (storage.MAX_SCAN_NOTES + 1)
    elif oversize == "aliases":
        runtime["resources"][0]["aliases"] = [
            str(i) for i in range(storage.MAX_RESOURCE_REFERENCES + 1)
        ]
    else:
        runtime["resources"][0]["metadata"] = {
            "pad": "x" * storage.MAX_JSON_FIELD_BYTES
        }

    assert not storage.StorageService.record_inventory(
        str(runner.id), runner.sid, payload
    )
    assert InventorySnapshot.objects.count() == 0
    assert storage.StorageService.record_inventory(str(runner.id), runner.sid, scan())
