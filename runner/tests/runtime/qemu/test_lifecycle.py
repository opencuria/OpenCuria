"""Guest lifecycle isolation and durable publication failure regressions."""

import asyncio
import os
import subprocess
import uuid
from dataclasses import dataclass, replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import libvirt
import pytest
from defusedxml.ElementTree import fromstring as parse_xml

from src.runtime.base import WorkspaceConfig
from src.runtime.diagnostics import OperationRejectedError
from src.runtime.qemu.guest_os import GuestOS
from src.runtime.qemu.network_filter import GuestNetwork
from tests.support.qemu import (
    ScratchRuntime,
    make_runtime,
    qcow,
    scratch_settings,
    state_runtime,
    xml_node,
)


async def test_guest_readiness_allows_inventory_and_other_guest_lifecycles(builder):
    r = builder
    first_id, second_id = str(uuid.uuid4()), str(uuid.uuid4())
    entered, release = asyncio.Event(), asyncio.Event()

    async def wait_for_ssh(instance_id):
        if instance_id == first_id:
            entered.set()
            await release.wait()

    r._wait_for_ssh.side_effect = wait_for_ssh
    base = r._resolve_build_base_image.return_value
    first = asyncio.create_task(
        r.create_workspace(WorkspaceConfig(workspace_id=first_id, image=str(base)))
    )
    await asyncio.wait_for(entered.wait(), 5)
    same_guest = asyncio.create_task(r.stop_workspace(first_id))
    try:
        scan = await asyncio.wait_for(r.inventory(), 3)
        assert scan.complete, scan.errors
        await asyncio.wait_for(
            r.create_workspace(
                WorkspaceConfig(workspace_id=second_id, image=str(base))
            ),
            3,
        )
        assert not same_guest.done()
        domain = r._get_domain(second_id)
        domain.suspend()
        await asyncio.wait_for(r.start_workspace(second_id), 3)
        assert domain.state()[0] == libvirt.VIR_DOMAIN_RUNNING
        domain.suspend()
        await asyncio.wait_for(r.stop_workspace(second_id), 3)
        assert domain.state()[0] == libvirt.VIR_DOMAIN_SHUTOFF
    finally:
        release.set()
        await first
        await same_guest
        for instance_id in (first_id, second_id):
            await r.remove_workspace(instance_id)


async def test_duplicate_create_keeps_existing_disk_and_domain(builder):
    r = builder
    workspace_id = str(uuid.uuid4())
    config = WorkspaceConfig(
        workspace_id=workspace_id, image=str(r._resolve_build_base_image.return_value)
    )
    await r.create_workspace(config)
    disk = r._disk_path(workspace_id)
    before = disk.stat()
    domain_uuid = r._get_domain(workspace_id).UUIDString()
    try:
        with pytest.raises(OperationRejectedError, match="already exists") as error:
            await r.create_workspace(config)
        assert error.value.code == "workspace_exists"
        after = disk.stat()
        assert (after.st_ino, after.st_size) == (before.st_ino, before.st_size)
        assert r._get_domain(workspace_id).UUIDString() == domain_uuid
    finally:
        await r.remove_workspace(workspace_id)


async def test_small_workspace_requests_reject_before_allocating_disk_or_network(
    builder,
):
    r = builder
    base = r._resolve_build_base_image.return_value
    await asyncio.to_thread(
        subprocess.run,
        ["qemu-img", "resize", str(base), "2G"],
        check=True,
        capture_output=True,
    )
    with pytest.raises(OperationRejectedError, match="image minimum 2 GiB") as small:
        await r.create_workspace(
            WorkspaceConfig(
                workspace_id="too-small", image=str(base), qemu_disk_size_gb=1
            )
        )
    assert small.value.code == "disk_below_image_minimum"
    assert not r._disk_path("too-small").exists()
    assert not any(
        network.name().endswith("too-small")
        for network in r._libvirt_conn().listAllNetworks(0)
    )
    overlay = await r._create_overlay_disk(
        "overlay", disk_size_gb=2, base_image=str(base)
    )
    assert (await r._image_info(overlay))["virtual-size"] == 2 * 1024**3
    with pytest.raises(OperationRejectedError) as existing:
        await r._create_overlay_disk("overlay", disk_size_gb=2, base_image=str(base))
    assert existing.value.code == "workspace_exists"
    target = r._snapshot_dir / "published.qcow2"
    published = await r._publish_image(overlay, target, {"operation_id": "capture"})
    assert published["min_disk_size_gb"] == 2
    assert published["virtual_size_bytes"] == 2 * 1024**3
    try:
        with pytest.raises(RuntimeError, match="image minimum 2 GiB"):
            await r.create_workspace_from_image_instance(
                "published",
                WorkspaceConfig(
                    workspace_id="clone", image="published", qemu_disk_size_gb=1
                ),
            )
        assert not r._disk_path("clone").exists()
        await r.create_workspace_from_image_instance(
            "published",
            WorkspaceConfig(
                workspace_id="clone", image="published", qemu_disk_size_gb=2
            ),
        )
        disk = r._disk_path("clone")
        assert (await r._image_info(disk))["virtual-size"] == 2 * 1024**3
        assert disk.stat().st_mode & 0o777 == 0o600
        assert target.stat().st_mode & 0o777 == 0o400
    finally:
        await r.remove_workspace("clone")
        overlay.unlink()


@pytest.mark.parametrize(
    "failure", ["enumeration", "xml", "host", "malformed-host", "unknown-prefix"]
)
async def test_subnet_allocation_fails_closed_on_incomplete_network_observation(
    builder, monkeypatch, failure
):
    from unittest.mock import MagicMock

    from src.runtime.qemu import network as qemu_network

    r = builder
    connection = MagicMock()
    network = MagicMock()
    network.name.return_value = "opencuria-ws-existing"
    network.XMLDesc.return_value = (
        "<network><ip address='10.100.0.1' netmask='255.255.255.252'/></network>"
    )
    connection.listAllNetworks.return_value = [network]
    connection.listAllDomains.return_value = []
    r._libvirt_conn = lambda: connection
    if failure == "enumeration":
        connection.listAllNetworks.side_effect = libvirt.libvirtError("unavailable")
    elif failure == "xml":
        network.XMLDesc.side_effect = libvirt.libvirtError("unavailable")
    elif failure == "host":
        monkeypatch.setattr(
            qemu_network,
            "run_host_program",
            MagicMock(side_effect=OSError("unavailable")),
        )
    elif failure == "malformed-host":
        monkeypatch.setattr(
            qemu_network,
            "run_host_program",
            MagicMock(return_value=SimpleNamespace(stdout="malformed")),
        )
    else:
        network.XMLDesc.return_value = "<network><ip address='10.100.0.1'/></network>"
    with pytest.raises((RuntimeError, OSError, libvirt.libvirtError)):
        await r._create_workspace_network("new")
    connection.networkDefineXML.assert_not_called()


@pytest.mark.parametrize("allocation", ["create", "clone"])
async def test_existing_noncanonical_domain_blocks_fresh_allocation_without_effects(
    builder, allocation
):
    r = builder
    instance_id = str(uuid.uuid4())
    foreign_disk = r._snapshot_dir / "noncanonical.qcow2"
    qcow(foreign_disk)
    domain = r._libvirt_conn().defineXML(f'''<domain type="test">
      <name>{r._domain_name(instance_id)}</name>
      <memory unit="KiB">131072</memory><vcpu>1</vcpu>
      <os><type>hvm</type></os><devices>
      <disk type="file" device="disk"><source file="{foreign_disk}"/>
      <target dev="vda" bus="virtio"/></disk></devices></domain>''')
    domain.create()
    before = domain.XMLDesc(libvirt.VIR_DOMAIN_XML_INACTIVE)
    before_uuid = domain.UUIDString()
    target = r._snapshot_dir / "published.qcow2"
    await r._publish_image(foreign_disk, target, {"operation_id": "capture"})
    allocate = (
        r.create_workspace(WorkspaceConfig(workspace_id=instance_id, image=str(target)))
        if allocation == "create"
        else r.create_workspace_from_image_instance(
            "published",
            WorkspaceConfig(workspace_id=instance_id, image="published"),
        )
    )
    try:
        with pytest.raises(OperationRejectedError, match="domain already exists"):
            await allocate
        assert domain.XMLDesc(libvirt.VIR_DOMAIN_XML_INACTIVE) == before
        assert domain.UUIDString() == before_uuid
        assert domain.isActive()
        assert not r._disk_path(instance_id).exists()
        assert not any(
            network.name() == r._workspace_network_name(instance_id)
            for network in r._libvirt_conn().listAllNetworks(0)
        )
    finally:
        domain.destroy()
        domain.undefine()


@pytest.mark.parametrize("failure", ["memory", "cpu", "disk", "disk-inspection"])
async def test_invalid_reconfigure_preserves_running_guest(builder, failure):
    r = builder
    instance_id = str(uuid.uuid4())
    base = r._resolve_build_base_image.return_value
    await r.create_workspace(WorkspaceConfig(workspace_id=instance_id, image=str(base)))
    domain = r._get_domain(instance_id)
    old_xml = domain.XMLDesc(0)
    old_size = (await r._image_info(r._disk_path(instance_id)))["virtual-size"]
    resources = {"qemu_vcpus": 1, "qemu_memory_mb": 128, "qemu_disk_size_gb": 1}
    if failure == "memory":
        resources["qemu_memory_mb"] = 0
    elif failure == "cpu":
        resources["qemu_vcpus"] = 0
    elif failure == "disk":
        await asyncio.to_thread(
            subprocess.run,
            ["qemu-img", "resize", str(r._disk_path(instance_id)), "2G"],
            check=True,
            capture_output=True,
        )
        old_size = 2 * 1024**3
    else:
        r._image_info = AsyncMock(side_effect=OSError("SSD unavailable"))
    r.stop_workspace = AsyncMock(wraps=r.stop_workspace)
    try:
        with pytest.raises((RuntimeError, ValueError, OSError)) as error:
            await r.reconfigure_workspace(instance_id, restart=True, **resources)
        refusal = {
            "memory": "invalid_resources",
            "cpu": "invalid_resources",
            "disk": "disk_shrink_unsupported",
        }.get(failure)
        if refusal is None:
            assert not isinstance(error.value, OperationRejectedError)
        else:
            assert isinstance(error.value, OperationRejectedError)
            assert error.value.code == refusal
        r.stop_workspace.assert_not_awaited()
        assert domain.state()[0] == libvirt.VIR_DOMAIN_RUNNING
        assert domain.XMLDesc(0) == old_xml
        if failure != "disk-inspection":
            assert (await r._image_info(r._disk_path(instance_id)))[
                "virtual-size"
            ] == old_size
    finally:
        if failure == "disk-inspection":
            del r._image_info
        await r.remove_workspace(instance_id)


async def test_runner_leaves_capacity_admission_to_the_control_plane(builder):
    """Guests larger than this host still activate; only the backend admits."""
    r = builder
    instance_id = str(uuid.uuid4())
    base = r._resolve_build_base_image.return_value
    vcpus = (os.cpu_count() or 1) + 1
    try:
        await r.create_workspace(
            WorkspaceConfig(
                workspace_id=instance_id,
                image=str(base),
                qemu_vcpus=vcpus,
                qemu_memory_mb=1024 * 1024,
                qemu_disk_size_gb=1,
            )
        )
        await r.stop_workspace(instance_id)
        await r.reconfigure_workspace(
            instance_id,
            restart=False,
            qemu_vcpus=vcpus,
            qemu_memory_mb=2 * 1024**2,
            qemu_disk_size_gb=1,
        )
        await r.start_workspace(instance_id)
        domain = r._get_domain(instance_id)
        assert domain.state()[0] == libvirt.VIR_DOMAIN_RUNNING
        assert domain.info()[1] == 2 * 1024**3
        assert domain.maxVcpus() == vcpus
    finally:
        await r.remove_workspace(instance_id)


async def test_reconfigure_failure_leaves_guest_stopped(builder):
    r = builder
    instance_id = str(uuid.uuid4())
    base = r._resolve_build_base_image.return_value
    await r.create_workspace(WorkspaceConfig(workspace_id=instance_id, image=str(base)))
    r._reconfigure_workspace = AsyncMock(side_effect=OSError("disk write failed"))
    try:
        with pytest.raises(OSError, match="disk write failed"):
            await r.reconfigure_workspace(
                instance_id,
                qemu_vcpus=1,
                qemu_memory_mb=128,
                qemu_disk_size_gb=1,
                restart=True,
            )
        assert r._get_domain(instance_id).state()[0] == libvirt.VIR_DOMAIN_SHUTOFF
    finally:
        await r.remove_workspace(instance_id)


_HYPERVISOR_STATES = [
    ("nostate", libvirt.VIR_DOMAIN_NOSTATE),
    ("running", libvirt.VIR_DOMAIN_RUNNING),
    ("blocked", libvirt.VIR_DOMAIN_BLOCKED),
    ("paused", libvirt.VIR_DOMAIN_PAUSED),
    ("shutdown", libvirt.VIR_DOMAIN_SHUTDOWN),
    ("shutoff", libvirt.VIR_DOMAIN_SHUTOFF),
    ("crashed", libvirt.VIR_DOMAIN_CRASHED),
    ("suspended", libvirt.VIR_DOMAIN_PMSUSPENDED),
]


@pytest.mark.parametrize(
    ("name", "state"), _HYPERVISOR_STATES, ids=[s[0] for s in _HYPERVISOR_STATES]
)
async def test_hypervisor_state_start(tmp_path, name, state):
    r, domain, current = state_runtime(tmp_path, state)
    wait_for_ssh = AsyncMock()
    r._wait_for_ssh = wait_for_ssh
    if name in ("nostate", "shutdown", "crashed"):
        with pytest.raises(RuntimeError, match="cannot start from libvirt state"):
            await r.start_workspace("guest")
        assert current[0] == state
    else:
        await r.start_workspace("guest")
        assert current[0] == (
            state if name == "blocked" else libvirt.VIR_DOMAIN_RUNNING
        )
    assert domain.create.call_count == int(name == "shutoff")
    assert domain.resume.call_count == int(name == "paused")
    assert domain.pMWakeup.call_count == int(name == "suspended")
    assert wait_for_ssh.await_count == int(name in ("shutoff", "paused", "suspended"))
    domain.destroy.assert_not_called()


@pytest.mark.parametrize(
    ("name", "state"), _HYPERVISOR_STATES, ids=[s[0] for s in _HYPERVISOR_STATES]
)
async def test_hypervisor_state_stop(tmp_path, monkeypatch, name, state):
    from src.runtime.qemu import lifecycle

    r, domain, current = state_runtime(tmp_path, state)

    async def shutdown_progress(*args):
        current[0] = libvirt.VIR_DOMAIN_SHUTOFF

    monkeypatch.setattr(lifecycle.asyncio, "sleep", shutdown_progress)
    await r.stop_workspace("guest")
    assert current[0] == libvirt.VIR_DOMAIN_SHUTOFF
    assert domain.shutdown.call_count == int(name in ("running", "blocked"))
    assert domain.destroy.call_count == int(
        name in ("nostate", "paused", "crashed", "suspended")
    )


@pytest.mark.parametrize("state", ["running", "paused"])
async def test_quiesce_interrupted_workspace_stops_exact_owned_guest(builder, state):
    r = builder
    instance_id = str(uuid.uuid4())
    await r.create_workspace(
        WorkspaceConfig(
            workspace_id=instance_id,
            image=str(r._resolve_build_base_image.return_value),
        )
    )
    if state == "paused":
        r._get_domain(instance_id).suspend()
    try:
        result = await r.quiesce_interrupted_workspace(instance_id)
        assert result == "stopped"
        assert r._get_domain(instance_id).state()[0] == libvirt.VIR_DOMAIN_SHUTOFF
        assert r._disk_path(instance_id).exists()
    finally:
        await r.remove_workspace(instance_id)


@pytest.mark.parametrize("corruption", ["metadata", "disk"])
async def test_quiesce_interrupted_workspace_rejects_unverified_identity(
    builder, corruption
):
    import xml.etree.ElementTree as ET

    r = builder
    instance_id = str(uuid.uuid4())
    await r.create_workspace(
        WorkspaceConfig(
            workspace_id=instance_id,
            image=str(r._resolve_build_base_image.return_value),
        )
    )
    domain = r._get_domain(instance_id)
    original = domain.XMLDesc(0)
    root = parse_xml(original)
    if corruption == "metadata":
        node = xml_node(
            root,
            "./metadata/{https://opencuria.dev/libvirt}workspace/{https://opencuria.dev/libvirt}workspace-id",
        )
        node.text = str(uuid.uuid4())
    else:
        xml_node(root, "./devices/disk[@device='disk']/source").set(
            "file", "/foreign.qcow2"
        )
    # Redefining a running domain changes only its next-boot definition. Boot
    # the corrupt definition so the recovery's initial live observation sees it.
    domain.destroy()
    domain = r._libvirt_conn().defineXML(ET.tostring(root, encoding="unicode"))
    domain.create()
    try:
        with pytest.raises(RuntimeError, match="ownership is unverified"):
            await r.quiesce_interrupted_workspace(instance_id)
        assert domain.state()[0] == libvirt.VIR_DOMAIN_RUNNING
    finally:
        domain.destroy()
        r._libvirt_conn().defineXML(original)
        await r.remove_workspace(instance_id)


async def test_quiesce_interrupted_workspace_rejects_changed_incarnation(builder):
    r = builder
    instance_id = str(uuid.uuid4())
    await r.create_workspace(
        WorkspaceConfig(
            workspace_id=instance_id,
            image=str(r._resolve_build_base_image.return_value),
        )
    )
    original_stop = r.stop_workspace

    async def change_incarnation(instance):
        await original_stop(instance)
        old = r._disk_path(instance)
        replacement = old.with_suffix(".replacement")
        await asyncio.to_thread(
            subprocess.run, ["cp", str(old), str(replacement)], check=True
        )
        replacement.replace(old)

    r.stop_workspace = AsyncMock(side_effect=change_incarnation)
    try:
        with pytest.raises(RuntimeError, match="shutdown could not be verified"):
            await r.quiesce_interrupted_workspace(instance_id)
    finally:
        await r.remove_workspace(instance_id)


@pytest.mark.parametrize("state", ["absent", "partial"])
async def test_quiesce_interrupted_workspace_absence_requires_all_resources_gone(
    builder, state
):
    r = builder
    instance_id = str(uuid.uuid4())
    if state == "partial":
        qcow(r._disk_path(instance_id))
        assert await r.quiesce_interrupted_workspace(instance_id) == "partial"
        assert not await r.workspace_removed(instance_id)
        assert r._disk_path(instance_id).exists()
        r._disk_path(instance_id).unlink()
    else:
        assert await r.quiesce_interrupted_workspace(instance_id) == "absent"


async def test_quiesce_interrupted_workspace_stop_failure_is_not_quiescence(builder):
    r = builder
    instance_id = str(uuid.uuid4())
    await r.create_workspace(
        WorkspaceConfig(
            workspace_id=instance_id,
            image=str(r._resolve_build_base_image.return_value),
        )
    )
    r.stop_workspace = AsyncMock(side_effect=OSError("libvirt connection lost"))
    try:
        with pytest.raises(OSError, match="connection lost"):
            await r.quiesce_interrupted_workspace(instance_id)
        assert r._get_domain(instance_id).state()[0] == libvirt.VIR_DOMAIN_RUNNING
    finally:
        await r.remove_workspace(instance_id)


async def test_partial_interruption_rejects_foreign_consumer(builder):
    r = builder
    instance_id = str(uuid.uuid4())
    disk = r._disk_path(instance_id)
    qcow(disk)
    domain = r._libvirt_conn().defineXML(f'''<domain type="test">
      <name>foreign-consumer</name><memory unit="KiB">131072</memory><vcpu>1</vcpu>
      <os><type>hvm</type></os><devices>
      <disk type="file" device="disk"><source file="{disk}"/>
      <target dev="vda" bus="virtio"/></disk></devices></domain>''')
    try:
        with pytest.raises(RuntimeError, match="physical dependents"):
            await r.quiesce_interrupted_workspace(instance_id)
        assert disk.exists()
        assert r._libvirt_conn().lookupByName("foreign-consumer")
    finally:
        domain.undefine()
        disk.unlink()


async def test_partial_interruption_rejects_incomplete_inventory(builder):
    from src.runtime.base import RuntimeInventory

    r = builder
    instance_id = str(uuid.uuid4())
    disk = r._disk_path(instance_id)
    qcow(disk)
    r.inventory = AsyncMock(return_value=RuntimeInventory(errors=["storage offline"]))
    with pytest.raises(RuntimeError, match="Incomplete inventory"):
        await r.quiesce_interrupted_workspace(instance_id)
    assert disk.exists()


@pytest.mark.parametrize("invalid", ["cpu-zero", "memory-negative", "disk-zero"])
@pytest.mark.parametrize("activation", ["create", "clone"])
async def test_invalid_initial_resources_have_no_effects(builder, activation, invalid):
    r = builder
    instance_id = str(uuid.uuid4())
    resource, value = invalid.split("-")
    values = {"zero": 0, "negative": -1}
    resources = {
        {"cpu": "qemu_vcpus", "memory": "qemu_memory_mb", "disk": "qemu_disk_size_gb"}[
            resource
        ]: values[value]
    }
    activate = (
        r.create_workspace(
            replace(
                WorkspaceConfig(
                    workspace_id=instance_id,
                    image=str(r._resolve_build_base_image.return_value),
                ),
                **resources,
            )
        )
        if activation == "create"
        else r.create_workspace_from_image_instance(
            "not-needed-before-validation",
            replace(
                WorkspaceConfig(
                    workspace_id=instance_id, image="not-needed-before-validation"
                ),
                **resources,
            ),
        )
    )
    with pytest.raises(OperationRejectedError, match="positive") as error:
        await activate
    assert error.value.code == "invalid_resources"
    assert list(r._disk_dir.iterdir()) == []
    assert r._libvirt_conn().listAllDomains(0) == []
    assert not any(
        network.name().startswith("opencuria-ws-")
        for network in r._libvirt_conn().listAllNetworks(0)
    )


@dataclass
class _ReadyRuntime:
    """A runtime whose guest networking, SSH and seed media are fakes."""

    runtime: ScratchRuntime
    destroy_network: AsyncMock
    create_network: AsyncMock


def qemu_ready(tmp_path: Path) -> _ReadyRuntime:
    r = make_runtime(tmp_path)
    r._ssh_states = {}
    r._host_key_cache = {}
    destroy_network = AsyncMock()
    create_network = AsyncMock(
        return_value=GuestNetwork("net", "10.100.1.1", "10.100.1.2")
    )
    r._destroy_workspace_network = destroy_network
    r._create_workspace_network = create_network
    r._wait_for_ssh = AsyncMock(return_value="10.100.1.2")
    r._wait_for_cloud_init = AsyncMock()
    r._settings = scratch_settings(
        tmp_path / "images", qemu_vcpus=2, qemu_memory_mb=2048
    )

    async def write_iso(
        instance_id: str,
        vm_ip: str | None = None,
        gateway: str | None = None,
        *,
        guest: GuestOS | None = None,
        action: str = "boot",
    ) -> Path:
        path = r._cloud_init_iso_path(instance_id)
        await asyncio.to_thread(path.write_bytes, b"cidata")
        return path

    r._create_cloud_init_iso = write_iso
    return _ReadyRuntime(r, destroy_network, create_network)


async def test_same_id_remove_then_create_clears_disk_iso_key(tmp_path):
    ready = qemu_ready(tmp_path)
    r = ready.runtime
    workspace_id = str(uuid.uuid4())
    base = r._snapshot_dir / "base.qcow2"
    qcow(base)
    disk = r._disk_path(workspace_id)
    qcow(disk, base)
    iso = r._cloud_init_iso_path(workspace_id)
    iso.write_bytes(b"cidata")
    key = r._host_key_file(workspace_id)
    key.write_text("10.100.1.2 ssh-ed25519 AAAA")
    r._host_key_cache[workspace_id] = key.read_text()

    def absent(instance_id: str) -> libvirt.virDomain:
        raise RuntimeError("absent")

    r._get_domain = absent

    await r.remove_workspace(workspace_id)
    assert not disk.exists()
    assert not iso.exists()
    assert not key.exists()
    assert workspace_id not in r._host_key_cache
    ready.destroy_network.assert_awaited_once_with(workspace_id)

    domain = MagicMock()
    r.conn.defineXML.return_value = domain
    created = await r.create_workspace(
        WorkspaceConfig(
            workspace_id=workspace_id,
            image=str(base),
            qemu_disk_size_gb=1,
        )
    )
    assert created == workspace_id
    assert r._disk_path(workspace_id).exists()
    assert r._cloud_init_iso_path(workspace_id).exists()
    ready.create_network.assert_awaited_with(workspace_id)
    domain.create.assert_called_once()
    info = await r._image_info(r._disk_path(workspace_id))
    assert info.get("backing-filename")


async def test_workspace_on_a_mismatched_publication_is_refused_before_allocation(
    builder,
):
    r = builder
    unpublished = r._resolve_build_base_image.return_value
    r._build_image_dir.mkdir()
    target = r._build_image_dir / f"{uuid.uuid4()}.qcow2"
    await r._publish_image(unpublished, target, {"operation_id": "build"})
    target.chmod(0o600)
    with target.open("r+b") as stream:
        stream.seek(-1, 2)
        stream.write(b"!")  # same size; only the digest can tell
    networks = {n.name() for n in r._libvirt_conn().listAllNetworks(0)}
    with pytest.raises(OperationRejectedError, match="sha256") as invalid:
        await r.create_workspace(
            WorkspaceConfig(workspace_id="on-corrupt", image=str(target))
        )
    assert invalid.value.code == "image_invalid"
    assert not r._disk_path("on-corrupt").exists()
    assert {n.name() for n in r._libvirt_conn().listAllNetworks(0)} == networks
    # Unpublished bases (cloud images) carry no marker and stay usable.
    overlay = await r._create_overlay_disk(
        "on-cloud-image", disk_size_gb=1, base_image=str(unpublished)
    )
    assert overlay.exists()
