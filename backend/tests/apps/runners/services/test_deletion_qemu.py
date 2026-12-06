"""Durable deletion graphs joined with real QEMU domains, disks and overlays."""

import json
import re
import uuid
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
from django.conf import settings
from django.utils import timezone

from apps.runners.domain.deletion import DeletionTarget
from apps.runners.models.images import ImageDeletionRequest
from apps.runners.repositories.deletion import DeletionRepository as Repo
from apps.runners.repositories.deletion_progress import (
    DeletionProgressRepository as Progress,
)
from apps.runners.services.composition import RunnerService
from apps.runners.services.storage import StorageService
from common.generated.realtime_runner import RUNNER_INVENTORY
from common.realtime_contract import parse_payload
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

#: The runner's recorded inventory of a real qcow2 overlay workspace
#: (runner/tests/runtime/qemu/test_inventory_example.py holds the runner to it).
EXAMPLE = (
    Path(settings.BASE_DIR).parent
    / "contracts/realtime/examples/runner_inventory_overlay_workspace.json"
)
PLACEHOLDER = re.compile(r"\{([a-z0-9_]+)\}")


def _substitute(value: object, values: dict[str, str]) -> object:
    """Replace the placeholders in every string of a JSON value."""
    if isinstance(value, str):
        return PLACEHOLDER.sub(lambda found: values[found.group(1)], value)
    if isinstance(value, list):
        return [_substitute(item, values) for item in value]
    if isinstance(value, dict):
        return {key: _substitute(item, values) for key, item in value.items()}
    return value


def inventory_example(**values: str) -> object:
    """The example payload with *values* (else its samples) for the placeholders."""
    example = json.loads(EXAMPLE.read_text())
    samples = {name: spec["sample"] for name, spec in example["placeholders"].items()}
    return _substitute(example["payload"], samples | values)


def test_real_qemu_domain_and_disk_join(runner, user):
    base = published_image(runner, user)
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
    preview = Repo.preview(DeletionTarget(runner.organization_id, "image", base.id))
    assert not preview["blockers"]
    assert preview["counts"] == {"images": 1, "workspaces": 1}
    request_deletion(runner, user, base, True)
    Progress.tick()
    assert dispatched().get().workspace_id == ws.id
    finish_deletion(
        RunnerService(sio_server=AsyncMock()), runner, dispatched().get().id
    )
    observe(runner, [resource(base)])
    Progress.tick()
    assert dispatched().filter(type="delete_image").count() == 1


def test_force_overlay_domain_and_cloud_init_seed_from_the_runner_example(runner, user):
    """Feed the runner's recorded inventory of a real VM to policy, not a blank graph."""
    # Unpublished until the runner reports where it stored the version.
    base = published_image(runner, user, "published", runner_ref="")
    ws = create_workspace(
        runner=runner,
        created_by=user,
        name="full VM",
        status="stopped",
        base_image_instance=base,
    )
    payload = parse_payload(
        RUNNER_INVENTORY,
        inventory_example(
            storage_root="/srv/opencuria-test",
            workspace_id=str(ws.id),
            image_instance_id=str(base.id),
            operation_id=str(base.creating_task_id),
            inventory_epoch=str(uuid.uuid4()),
            collected_at=timezone.now().isoformat(),
        ),
    )
    assert payload is not None
    [scan] = payload.get("runtimes", [])
    resources = scan["resources"]
    base.runner_ref = next(r["resource_id"] for r in resources if r["kind"] == "image")
    base.save(update_fields=["runner_ref"])
    assert StorageService.record_inventory(str(runner.id), runner.sid, dict(payload))
    graph = Repo.preview(DeletionTarget(runner.organization_id, "image", base.id))
    assert not graph["blockers"]
    assert graph["counts"] == {"images": 1, "workspaces": 1}
    assert len(graph["resources"]) == 4  # image -> overlay -> domain + seed
    plan = request_deletion(runner, user, base, True)
    Progress.tick()
    row = ImageDeletionRequest.objects.get(pk=plan["id"])
    assert list(row.children) == ["workspace:" + str(ws.id)]
    assert Progress.delivery_allowed(next(iter(row.children.values())))
