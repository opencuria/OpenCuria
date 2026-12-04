"""Workspace removal: every canonical resource must be gone, dependents fence it."""

import json
import uuid
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import libvirt
import pytest

from src.config import RunnerSettings
from src.runtime.base import WorkspaceConfig
from tests.support.interface import make_executor
from tests.support.qemu import cloud_init_domain, make_runtime, qcow, source_domain


async def test_domain_discovery_failure_is_never_authoritative_absence(tmp_path):
    from unittest.mock import MagicMock

    r = make_runtime(tmp_path)
    domain = MagicMock()
    domain.name.return_value = "opencuria-workspace-guest"
    domain.state.side_effect = libvirt.libvirtError("connection lost during scan")
    r._libvirt_conn.return_value.listAllDomains.return_value = [domain]
    with pytest.raises(libvirt.libvirtError, match="connection lost"):
        await r.list_workspaces()


@pytest.mark.parametrize(
    "resource", ["disk", "iso", "seed", "host-key", "symlink", "domain", "network"]
)
async def test_workspace_absence_requires_every_canonical_resource_gone(
    tmp_path, resource
):
    from unittest.mock import MagicMock

    r = make_runtime(tmp_path)
    r._libvirt_conn.return_value.listAllNetworks.return_value = []
    instance_id = "removed-guest"
    assert await r.workspace_removed(instance_id)
    paths = {
        "disk": r._disk_path(instance_id),
        "iso": r._cloud_init_iso_path(instance_id),
        "seed": r._disk_dir / f"{instance_id}-cloud-init",
        "host-key": r._host_key_file(instance_id),
        "symlink": r._disk_path(instance_id),
    }
    if resource in ("domain", "network"):
        item = MagicMock()
        if resource == "domain":
            item.name.return_value = r._domain_name(instance_id)
            r._libvirt_conn.return_value.listAllDomains.return_value = [item]
        else:
            item.name.return_value = r._workspace_network_name(instance_id)
            r._libvirt_conn.return_value.listAllNetworks.return_value = [item]
    elif resource == "seed":
        paths[resource].mkdir()
    elif resource == "symlink":
        paths[resource].symlink_to(tmp_path / "missing")
    else:
        paths[resource].touch()
    assert not await r.workspace_removed(instance_id)


@pytest.mark.parametrize("failure", ["domain", "network", "storage"])
async def test_workspace_absence_never_hides_unavailable_observation(tmp_path, failure):
    r = make_runtime(tmp_path)
    r._libvirt_conn.return_value.listAllNetworks.return_value = []
    if failure == "domain":
        r._libvirt_conn.return_value.listAllDomains.side_effect = OSError(
            "domain offline"
        )
    elif failure == "network":
        r._libvirt_conn.return_value.listAllNetworks.side_effect = OSError(
            "network offline"
        )
    else:
        r._disk_dir.rmdir()
    with pytest.raises(
        OSError, match=r"No such file or directory|domain offline|network offline"
    ):
        await r.workspace_removed("removed-guest")


async def test_restarted_partial_create_can_be_recovered_and_removed(
    builder, tmp_path, monkeypatch
):
    from src.service import WorkspaceService
    from src.services.operation_journal import Journal
    from tests.support.interface import Socket, command

    r = builder
    workspace_id = str(uuid.uuid4())
    data = command(target=workspace_id)
    state_dir = tmp_path / "journal"
    journal = Journal(str(state_dir), defer_recovery=True)
    journal.begin("task:create_workspace", data)
    qcow(r._disk_path(workspace_id))
    journal.close()
    journal = Journal(str(state_dir), defer_recovery=True)
    service = WorkspaceService(r, RunnerSettings(state_dir=str(state_dir)))
    service.journal = journal
    handler = AsyncMock()
    executor = make_executor(
        Socket(handler),
        journal,
        observer=service,
        reconciler=service.publication_evidence,
    )
    monkeypatch.setattr("src.operations.executor.disk_helpers_active", lambda: False)
    service.lifecycle._confirm_workspace_ended = AsyncMock()
    try:
        await executor.replay()
        evidence = await executor.inspect(data)
        assert evidence["quiescent"]
        assert evidence["execution_finished"]
        assert evidence["workspace_status"] == "unknown"
        assert evidence["outcome_known"] is False
        assert "credentials_present" not in evidence
        handler.assert_not_awaited()
        assert r._disk_path(workspace_id).exists()
        await service.lifecycle.remove_workspace(uuid.UUID(workspace_id))
        assert await r.workspace_removed(workspace_id)
    finally:
        journal.close()


async def test_unowned_partial_create_cannot_be_removed(builder, tmp_path):
    from src.service import WorkspaceService
    from src.services.operation_journal import Journal

    r = builder
    workspace_id = str(uuid.uuid4())
    disk = r._disk_path(workspace_id)
    qcow(disk)
    journal = Journal(str(tmp_path / "journal"), defer_recovery=True)
    service = WorkspaceService(r, RunnerSettings(state_dir=str(tmp_path / "journal")))
    service.journal = journal
    try:
        with pytest.raises(RuntimeError, match="physical registry identity"):
            await service.lifecycle.remove_workspace(uuid.UUID(workspace_id))
        assert disk.exists()
        assert not service.registry.workspace_exists(uuid.UUID(workspace_id))
    finally:
        journal.close()


async def test_owned_partial_create_removal_retries_failed_observation(
    builder, tmp_path
):
    from src.service import WorkspaceService
    from src.services.operation_journal import Journal
    from tests.support.interface import command

    r = builder
    workspace_id = str(uuid.uuid4())
    data = command(target=workspace_id)
    disk = r._disk_path(workspace_id)
    qcow(disk)
    journal = Journal(str(tmp_path / "journal"), defer_recovery=True)
    journal.begin("task:create_workspace", data)
    service = WorkspaceService(r, RunnerSettings(state_dir=str(tmp_path / "journal")))
    service.journal = journal
    service.lifecycle._confirm_workspace_ended = AsyncMock()
    quiesce = r.quiesce_interrupted_workspace
    r.quiesce_interrupted_workspace = AsyncMock(side_effect=OSError("libvirt offline"))
    try:
        with pytest.raises(OSError, match="libvirt offline"):
            await service.lifecycle.remove_workspace(uuid.UUID(workspace_id))
        assert disk.exists()
        assert not service.registry.workspace_exists(uuid.UUID(workspace_id))
        r.quiesce_interrupted_workspace = quiesce
        await service.lifecycle.remove_workspace(uuid.UUID(workspace_id))
        assert await r.workspace_removed(workspace_id)
    finally:
        journal.close()


async def test_owned_guest_missing_registry_can_be_removed(builder, tmp_path):
    from src.service import WorkspaceService
    from src.services.operation_journal import Journal
    from tests.support.interface import command

    r = builder
    workspace_id = str(uuid.uuid4())
    await r.create_workspace(
        WorkspaceConfig(
            workspace_id=workspace_id,
            image=str(r._resolve_build_base_image.return_value),
        )
    )
    journal = Journal(str(tmp_path / "journal"), defer_recovery=True)
    journal.begin("task:create_workspace", command(target=workspace_id))
    service = WorkspaceService(r, RunnerSettings(state_dir=str(tmp_path / "journal")))
    service.journal = journal
    service.lifecycle._confirm_workspace_ended = AsyncMock()
    try:
        assert not service.registry.workspace_exists(uuid.UUID(workspace_id))
        await service.lifecycle.remove_workspace(uuid.UUID(workspace_id))
        assert await r.workspace_removed(workspace_id)
    finally:
        journal.close()


def _invalidate_marker(path, corruption):
    marker = path.with_suffix(".manifest.json")
    if corruption == "json":
        marker.write_text("{invalid JSON")
    else:
        manifest = json.loads(marker.read_text())
        marker.write_text(json.dumps({**manifest, "sha256": "wrong"}))


@pytest.mark.parametrize("corruption", ["hash", "json"])
async def test_invalid_publication_does_not_block_unrelated_workspace_removal(
    builder, corruption
):
    r = builder
    workspace_id = str(uuid.uuid4())
    base = r._resolve_build_base_image.return_value
    await r.create_workspace(
        WorkspaceConfig(workspace_id=workspace_id, image=str(base))
    )
    target = r._snapshot_dir / "damaged.qcow2"
    await r._publish_image(base, target, {"operation_id": "publication"})
    _invalidate_marker(target, corruption)
    scan = await r.inventory()
    assert scan.complete, scan.errors
    damaged = next(
        resource for resource in scan.resources if resource.resource_id == str(target)
    )
    assert damaged.state == "unknown"
    assert damaged.metadata["diagnostic_code"] == "invalid_publication"
    with pytest.raises(RuntimeError, match="Unknown image"):
        await r.delete_image_instance("damaged")
    with pytest.raises((RuntimeError, ValueError), match=r"manifest|JSON|property"):
        await r.create_workspace_from_image_instance(
            "damaged", WorkspaceConfig(workspace_id=str(uuid.uuid4()), image="damaged")
        )
    await r.remove_workspace(workspace_id)
    assert await r.workspace_removed(workspace_id)
    assert target.exists()


@pytest.mark.parametrize("corruption", ["hash", "json"])
async def test_invalid_publication_still_fences_its_backing_dependencies(
    builder, corruption
):
    r = builder
    workspace_id = str(uuid.uuid4())
    disk = r._disk_path(workspace_id)
    qcow(disk)
    target = r._snapshot_dir / "damaged.qcow2"
    qcow(target, disk)
    target.with_suffix(".manifest.json").write_text(
        json.dumps(
            {
                "image_path": str(target),
                "size_bytes": target.stat().st_size,
                "sha256": r._publication_digest(target),
            }
        )
    )
    _invalidate_marker(target, corruption)
    scan = await r.inventory()
    assert scan.complete, scan.errors
    damaged = next(
        resource for resource in scan.resources if resource.resource_id == str(target)
    )
    assert damaged.state == "unknown"
    assert damaged.dependencies == [str(disk)]
    with pytest.raises(RuntimeError, match="physical dependents"):
        await r.remove_workspace(workspace_id)
    assert disk.exists()
    assert target.exists()


async def test_unreadable_published_disk_keeps_dependency_fence(builder):
    r = builder
    workspace_id = str(uuid.uuid4())
    qcow(r._disk_path(workspace_id))
    target = r._snapshot_dir / "damaged.qcow2"
    qcow(target)
    target.with_suffix(".manifest.json").write_text("{invalid JSON")
    with target.open("r+b") as stream:
        stream.truncate(80)
    assert not (await r.inventory()).complete
    with pytest.raises(RuntimeError, match="Incomplete inventory"):
        await r.remove_workspace(workspace_id)
    assert target.exists()
    assert r._disk_path(workspace_id).exists()


async def test_stale_removed_lineage_cannot_delete_reallocated_partial_disk(
    builder, tmp_path
):
    from src.service import WorkspaceService
    from src.services.operation_journal import Journal
    from tests.support.interface import command

    r = builder
    workspace_id = str(uuid.uuid4())
    data = command(target=workspace_id)
    journal = Journal(str(tmp_path / "journal"), defer_recovery=True)
    journal.begin("task:create_workspace", data)
    journal.finish(data["operation_id"], "workspace:created", data)
    removal = command(str(uuid.uuid4()), workspace_id)
    journal.begin("task:remove_workspace", removal)
    journal.finish(removal["operation_id"], "workspace:removed", removal)
    disk = r._disk_path(workspace_id)
    qcow(disk)
    before = disk.stat()
    service = WorkspaceService(r, RunnerSettings(state_dir=str(tmp_path / "journal")))
    service.journal = journal
    r.quiesce_interrupted_workspace = AsyncMock()
    try:
        with pytest.raises(RuntimeError, match="physical registry identity"):
            await service.lifecycle.remove_workspace(uuid.UUID(workspace_id))
        r.quiesce_interrupted_workspace.assert_not_awaited()
        after = disk.stat()
        assert (after.st_ino, after.st_size) == (before.st_ino, before.st_size)
    finally:
        journal.close()


async def test_failed_remove_retains_disk(tmp_path):
    r = make_runtime(tmp_path)
    r._ssh_states = {}
    disk = r._disk_dir / "workspace.qcow2"
    qcow(disk)
    dom = MagicMock()
    dom.state.return_value = (libvirt.VIR_DOMAIN_RUNNING, 0)
    dom.destroy.side_effect = libvirt.libvirtError("failure")
    r._get_domain = lambda _: dom
    with pytest.raises(RuntimeError, match="retained"):
        await r.remove_workspace("workspace")
    assert disk.exists()


async def test_explicit_partial_create_removal_preserves_unrelated_disk(tmp_path):
    r = make_runtime(tmp_path)
    r._ssh_states = {}
    r._host_key_cache = {}
    r._host_key_file = lambda instance: tmp_path / (instance + ".pub")
    r._destroy_workspace_network = AsyncMock()
    r._get_domain = lambda _: (_ for _ in ()).throw(RuntimeError("not defined"))
    workspace_id = str(uuid.uuid4())
    disk = r._disk_dir / (workspace_id + ".qcow2")
    other = r._disk_dir / "other.qcow2"
    qcow(disk)
    qcow(other)
    await r.remove_workspace(workspace_id)
    assert not disk.exists()
    assert other.exists()


@pytest.mark.parametrize(
    ("state", "persistent"),
    [
        (libvirt.VIR_DOMAIN_RUNNING, True),
        (libvirt.VIR_DOMAIN_PAUSED, True),
        (libvirt.VIR_DOMAIN_PAUSED, False),
        (libvirt.VIR_DOMAIN_SHUTOFF, True),
    ],
)
async def test_workspace_remove_confirms_domain_gone_before_cleanup(
    tmp_path: Path, state: int, persistent: bool
) -> None:
    """Paused and transient guests must release their disks before cleanup."""
    r = make_runtime(tmp_path)
    ws = str(uuid.uuid4())
    disk = r._disk_path(ws)
    qcow(disk)
    domain, iso = cloud_init_domain(r, ws, disk)
    domains = r._libvirt_conn.return_value.listAllDomains.return_value
    active = state != libvirt.VIR_DOMAIN_SHUTOFF
    domain.state.return_value = (state, 0)
    domain.isActive.return_value = active
    domain.isPersistent.return_value = persistent
    r._ssh_states = {}
    r._host_key_cache = {ws: "host-key"}
    key = tmp_path / "host-key"
    key.write_text("host-key")
    r._host_key_file = lambda _: key

    def destroy() -> None:
        assert disk.exists()
        assert iso.exists()
        assert key.exists()
        domain.isActive.return_value = False
        if not persistent:
            domains.remove(domain)

    def undefine(_flags: int) -> None:
        assert not domain.isActive()
        assert disk.exists()
        assert iso.exists()
        assert key.exists()
        domains.remove(domain)

    async def remove_network(_instance_id: str) -> None:
        assert not domains
        assert disk.exists()
        assert iso.exists()
        assert key.exists()

    domain.destroy.side_effect = destroy
    domain.undefineFlags.side_effect = undefine
    r._destroy_workspace_network = AsyncMock(side_effect=remove_network)

    await r.remove_workspace(ws)

    assert domain.destroy.call_count == int(active)
    assert domain.undefineFlags.call_count == int(persistent)
    r._destroy_workspace_network.assert_awaited_once_with(ws)
    assert not domains
    assert not disk.exists()
    assert not iso.exists()
    assert not key.exists()
    assert ws not in r._host_key_cache
    assert (await r.inventory()).complete


@pytest.mark.parametrize("failure", ["destroy", "undefine", "present", "enumeration"])
async def test_unverified_domain_removal_retains_network_disk_seed_and_key(
    tmp_path: Path, failure: str
) -> None:
    """Failed disposal or absence verification must preserve recovery material."""
    r = make_runtime(tmp_path)
    ws = str(uuid.uuid4())
    disk = r._disk_path(ws)
    qcow(disk)
    domain, iso = cloud_init_domain(r, ws, disk)
    domains = r._libvirt_conn.return_value.listAllDomains.return_value
    domain.state.return_value = (libvirt.VIR_DOMAIN_PAUSED, 0)
    domain.isActive.return_value = True
    r._ssh_states = {}
    r._host_key_cache = {ws: "host-key"}
    key = tmp_path / "host-key"
    key.write_text("host-key")
    r._host_key_file = lambda _: key
    r._destroy_workspace_network = AsyncMock()

    if failure == "destroy":
        domain.destroy.side_effect = libvirt.libvirtError("stop denied")
    elif failure == "undefine":
        domain.undefineFlags.side_effect = libvirt.libvirtError("undefine denied")
    elif failure == "present":
        domain.undefineFlags.side_effect = None
    else:
        r._libvirt_conn.return_value.listAllDomains.side_effect = [
            domains,
            libvirt.libvirtError("enumeration denied"),
        ]

    with pytest.raises(RuntimeError, match="retained"):
        await r.remove_workspace(ws)

    assert disk.exists()
    assert iso.exists()
    assert key.exists()
    assert r._host_key_cache[ws] == "host-key"
    r._destroy_workspace_network.assert_not_awaited()
    if failure == "destroy":
        domain.undefineFlags.assert_not_called()


@pytest.mark.parametrize("persistent", [True, False])
async def test_paused_workspace_removal_with_libvirt_test_driver(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, persistent: bool
) -> None:
    """Exercise paused persistent/transient removal with the real libvirt API."""
    if not hasattr(libvirt, "open"):
        pytest.skip("requires libvirt test driver")
    host = tmp_path / "host.xml"
    host.write_text("<node/>")
    try:
        connection = libvirt.open("test://" + str(host))
    except libvirt.libvirtError:
        pytest.skip("requires libvirt test driver")
    try:
        # The test driver has no NVRAM support; destroy/undefine remain real calls.
        monkeypatch.setattr(libvirt, "VIR_DOMAIN_UNDEFINE_NVRAM", 0)
        r = make_runtime(tmp_path)
        r._libvirt_conn = lambda: connection
        r._ssh_states = {}
        r._host_key_cache = {}
        r._host_key_file = lambda _: tmp_path / "host-key"
        r._destroy_workspace_network = AsyncMock()
        ws = str(uuid.uuid4())
        disk = r._disk_path(ws)
        qcow(disk)
        iso = r._cloud_init_iso_path(ws)
        iso.write_bytes(bytes(2048))
        xml = (
            f'<domain type="test"><name>{r._domain_name(ws)}</name>'
            '<memory unit="KiB">65536</memory><vcpu>1</vcpu>'
            '<os><type>hvm</type></os><devices><disk type="file" device="disk">'
            f'<source file="{disk}"/><target dev="vda" bus="virtio"/></disk>'
            f'<disk type="file" device="cdrom"><source file="{iso}"/>'
            '<target dev="sda" bus="sata"/></disk></devices></domain>'
        )
        if persistent:
            domain = connection.defineXML(xml)
            domain.create()
        else:
            domain = connection.createXML(xml, 0)
        domain.suspend()
        assert domain.state()[0] == libvirt.VIR_DOMAIN_PAUSED
        assert domain.isActive()

        await r.remove_workspace(ws)

        assert not connection.listAllDomains(0)
        assert not disk.exists()
        assert not iso.exists()
        assert (await r.inventory()).complete
    finally:
        connection.close()


@pytest.mark.parametrize("blocker", ["foreign", "overlay", "partial"])
@pytest.mark.parametrize(
    "state", [libvirt.VIR_DOMAIN_RUNNING, libvirt.VIR_DOMAIN_PAUSED]
)
async def test_workspace_remove_checks_graph_before_destroy(
    tmp_path: Path, blocker: str, state: int
) -> None:
    r = make_runtime(tmp_path)
    workspace_id = str(uuid.uuid4())
    disk = r._disk_path(workspace_id)
    qcow(disk)
    domain = source_domain(r, workspace_id, disk)
    domain.state.return_value = (state, 0)
    domain.isActive.return_value = True
    if blocker == "foreign":
        foreign = MagicMock()
        foreign.name.return_value = "foreign"
        foreign.XMLDesc.return_value = domain.XMLDesc.return_value
        r._libvirt_conn.return_value.listAllDomains.return_value.append(foreign)
    elif blocker == "overlay":
        qcow(r._snapshot_dir / "descendant.qcow2", disk)
    else:
        r._libvirt_conn.return_value.listAllDomains.side_effect = libvirt.libvirtError(
            "offline"
        )
    with pytest.raises(RuntimeError, match=r"dependents|Incomplete"):
        await r.remove_workspace(workspace_id)
    domain.destroy.assert_not_called()
    domain.undefineFlags.assert_not_called()
    assert disk.exists()


async def test_workspace_delete_rechecks_after_undefine(tmp_path):
    r = make_runtime(tmp_path)
    ws = str(uuid.uuid4())
    disk = r._disk_path(ws)
    qcow(disk)
    domain = source_domain(r, ws, disk)
    r._ssh_states = {}
    r._destroy_workspace_network = AsyncMock()

    def undefine(_flags: int) -> None:
        r._libvirt_conn.return_value.listAllDomains.return_value.remove(domain)
        qcow(r._snapshot_dir / "late.qcow2", disk)

    domain.undefineFlags.side_effect = undefine
    with pytest.raises(RuntimeError, match="dependents"):
        await r.remove_workspace(ws)
    assert disk.exists()
