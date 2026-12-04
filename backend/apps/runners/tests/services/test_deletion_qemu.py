"""Durable deletion graphs joined with real QEMU domains, disks and overlays."""

from unittest.mock import AsyncMock

import pytest

from apps.runners.domain.deletion import DeletionTarget
from apps.runners.models.images import ImageDeletionRequest
from apps.runners.repositories.deletion import DeletionRepository as Repo
from apps.runners.repositories.deletion_progress import (
    DeletionProgressRepository as Progress,
)
from apps.runners.services.composition import RunnerService
from apps.runners.tests.factories import create_workspace
from apps.runners.tests.support import (
    dispatched,
    finish_deletion,
    observe,
    published_image,
    request_deletion,
    resource,
)

pytestmark = pytest.mark.django_db(transaction=True)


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


def test_force_real_qcow_overlay_domain_and_cloud_init(runner, user, tmp_path):
    """Feed actual runner discovery to policy, not a hand-written blank VM graph."""
    import json
    import subprocess
    from pathlib import Path

    root = Path(__file__).resolve().parents[5]
    runner_dir = root / "runner"
    if not (runner_dir / ".venv/bin/python").exists():
        pytest.skip("Requires runner environment and qemu-img")
    # Unpublished until the runner reports where it stored the version.
    base = published_image(runner, user, "published", runner_ref="")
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
from tests.support.qemu import cloud_init_domain, make_runtime, qcow
async def run():
    r = make_runtime(Path(sys.argv[1]))
    base = r._snapshot_dir / 'published.qcow2'
    source = r._disk_dir / 'source.qcow2'
    qcow(source)
    await r._publish_image(source, base, {
        'image_instance_id': sys.argv[2], 'operation_id': sys.argv[5]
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
    graph = Repo.preview(DeletionTarget(runner.organization_id, "image", base.id))
    assert not graph["blockers"]
    assert graph["counts"] == {"images": 1, "workspaces": 1}
    assert len(graph["resources"]) == 4  # image -> overlay -> domain + seed
    plan = request_deletion(runner, user, base, True)
    Progress.tick()
    row = ImageDeletionRequest.objects.get(pk=plan["id"])
    assert list(row.children) == ["workspace:" + str(ws.id)]
    assert Progress.delivery_allowed(next(iter(row.children.values())))
