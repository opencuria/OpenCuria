"""Hypervisor observation: listed, direct and inventory states agree; cache roots;
workspace incarnations."""

import asyncio
import os
import threading
import uuid
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, call

import libvirt
import pytest
from defusedxml import EntitiesForbidden

from src.config import RunnerSettings
from src.runtime.json_values import JsonObject
from src.runtime.qemu.runtime import QemuRuntime
from tests.support.qemu import (
    ScratchRuntime,
    make_runtime,
    qcow,
    source_domain,
    state_runtime,
)

_OBSERVATION_STATES = [
    ("nostate", libvirt.VIR_DOMAIN_NOSTATE, "unknown"),
    ("running", libvirt.VIR_DOMAIN_RUNNING, "running"),
    ("blocked", libvirt.VIR_DOMAIN_BLOCKED, "running"),
    ("paused", libvirt.VIR_DOMAIN_PAUSED, "paused"),
    ("shutdown", libvirt.VIR_DOMAIN_SHUTDOWN, "stopping"),
    ("shutoff", libvirt.VIR_DOMAIN_SHUTOFF, "stopped"),
    ("crashed", libvirt.VIR_DOMAIN_CRASHED, "failed"),
    ("suspended", libvirt.VIR_DOMAIN_PMSUSPENDED, "suspended"),
    ("unrecognized", 99, "unknown"),
]


def _observed_domain_runtime(tmp_path, state):
    """Supply a readable graph and a libvirt state independent of isActive."""
    r, domain, _ = state_runtime(tmp_path, state)
    instance_id = str(uuid.uuid4())
    disk = r._disk_path(instance_id)
    qcow(disk)
    domain.name.return_value = r._domain_name(instance_id)
    domain.UUIDString.return_value = "exact-domain"
    domain.XMLDesc.return_value = (
        f'<domain><devices><disk device="disk"><source file="{disk}"/>'
        "</disk></devices></domain>"
    )
    # Even when libvirt says the domain has allocated resources, it need not be
    # able to run commands. The power-state observation must own usability.
    domain.isActive.return_value = True
    r.conn.listAllDomains.return_value = [domain]
    return r, domain, instance_id


@pytest.mark.parametrize(
    ("name", "state", "expected"),
    _OBSERVATION_STATES,
    ids=[row[0] for row in _OBSERVATION_STATES],
)
async def test_listed_hypervisor_state_matches_direct_status(
    tmp_path, name, state, expected
):
    r, domain, instance_id = _observed_domain_runtime(tmp_path, state)
    direct = await r.get_workspace_status(instance_id)
    listed = await r.list_workspaces()
    assert direct.status == expected
    assert len(listed) == 1
    assert listed[0].workspace_id == instance_id
    assert listed[0].status == expected
    domain.create.assert_not_called()
    domain.destroy.assert_not_called()


@pytest.mark.parametrize(
    ("name", "state", "expected"),
    _OBSERVATION_STATES,
    ids=[row[0] for row in _OBSERVATION_STATES],
)
async def test_inventory_hypervisor_state_is_not_inferred_from_activity(
    tmp_path, name, state, expected
):
    from src.service import WorkspaceService
    from tests.support.interface import command

    r, domain, instance_id = _observed_domain_runtime(tmp_path, state)
    scan = await r.inventory()
    assert scan.complete, scan.errors
    guest = next(
        resource for resource in scan.resources if resource.kind == "workspace"
    )
    assert guest.state == ("exited" if expected == "stopped" else expected)
    service = WorkspaceService(r, RunnerSettings(state_dir=str(tmp_path / "journal")))
    evidence = await service.operation_workspace_evidence(
        command(target=instance_id), await service.inventory_for_runner()
    )
    assert evidence["workspace_status"] == {
        "running": "running",
        "stopped": "stopped",
    }.get(expected, "unknown")
    assert "credentials_present" not in evidence
    domain.create.assert_not_called()
    domain.destroy.assert_not_called()


async def test_slow_inventory_filesystem_probe_does_not_block_heartbeat(
    tmp_path, monkeypatch
):
    r = make_runtime(tmp_path)
    entered, release = threading.Event(), threading.Event()
    statvfs = os.statvfs

    def delayed(path):
        entered.set()
        assert release.wait(5), "test did not release filesystem probe"
        return statvfs(path)

    monkeypatch.setattr(os, "statvfs", delayed)
    task = asyncio.create_task(r.inventory())
    try:
        assert await asyncio.to_thread(entered.wait, 3)
        await asyncio.wait_for(asyncio.sleep(0), 0.2)
    finally:
        release.set()
    assert (await task).complete


async def test_fresh_runtime_initializes_cache_before_first_inventory(
    tmp_path, monkeypatch
):
    cache = tmp_path / "fresh" / "image-cache"
    settings = RunnerSettings.model_validate(
        {
            "qemu_disk_dir": str(tmp_path / "disks"),
            "qemu_snapshot_dir": str(tmp_path / "snapshots"),
            "qemu_image_cache_dir": str(cache),
            "qemu_ssh_key_path": str(tmp_path / "ssh" / "runner-key"),
        }
    )
    assert not cache.exists()
    monkeypatch.setattr(QemuRuntime, "_ensure_ssh_keypair", MagicMock())
    monkeypatch.setattr(QemuRuntime, "_build_image_dir", tmp_path / "base-images")
    runtime = QemuRuntime(settings)
    conn = MagicMock()
    conn.listAllDomains.return_value = []
    runtime._libvirt_conn = lambda: conn
    resolve_base = MagicMock()
    runtime._resolve_build_base_image = resolve_base
    scan = await runtime.inventory()
    assert cache.is_dir()
    assert cache.stat().st_mode & 0o777 == 0o711
    assert scan.complete, scan.errors
    assert scan.resources == []
    resolve_base.assert_not_called()


def test_fresh_runtime_cache_permission_failure_is_explicit(tmp_path, monkeypatch):
    cache = tmp_path / "image-cache"
    settings = RunnerSettings.model_validate(
        {
            "qemu_disk_dir": str(tmp_path / "disks"),
            "qemu_snapshot_dir": str(tmp_path / "snapshots"),
            "qemu_image_cache_dir": str(cache),
        }
    )
    mkdir = Path.mkdir

    def denied(path, *args, **kwargs):
        if path == cache:
            raise PermissionError("read-only cache root")
        return mkdir(path, *args, **kwargs)

    monkeypatch.setattr(Path, "mkdir", denied)
    keypair = MagicMock()
    monkeypatch.setattr(QemuRuntime, "_ensure_ssh_keypair", keypair)
    monkeypatch.setattr(QemuRuntime, "_build_image_dir", tmp_path / "base-images")
    with pytest.raises(RuntimeError, match=r"Missing permissions.*image-cache"):
        QemuRuntime(settings)
    keypair.assert_not_called()


def test_libvirt_errors_raise_without_a_stderr_report(monkeypatch):
    """Expected misses (Domain not found) must not spam the runner's stderr."""
    handlers = []
    monkeypatch.setattr(
        libvirt, "registerErrorHandler", lambda handler, ctx: handlers.append(handler)
    )
    opened = MagicMock()
    uris: list[str] = []

    def open_connection(uri: str) -> libvirt.virConnect:
        uris.append(uri)
        return opened

    monkeypatch.setattr(libvirt, "open", open_connection)
    host = object.__new__(QemuRuntime)
    host._conn = None

    assert host._libvirt_conn() is opened
    assert uris == ["qemu:///system"]
    assert len(handlers) == 1
    assert handlers[0](None, ("error",)) is None


def _incarnation_runtime(
    tmp_path: Path,
) -> tuple[ScratchRuntime, MagicMock, str, Path]:
    """A stopped workspace domain over one real qcow2 disk."""
    r = make_runtime(tmp_path)
    workspace_id = str(uuid.uuid4())
    disk = r._disk_path(workspace_id).absolute()
    qcow(disk)
    return r, source_domain(r, workspace_id, disk), workspace_id, disk


async def test_incarnation_is_the_exact_domain_with_its_disk_identities(tmp_path):
    r, domain, workspace_id, disk = _incarnation_runtime(tmp_path)
    stat = disk.stat()
    assert await r.workspace_incarnation(workspace_id) == (
        {
            "runtime": "qemu",
            "resource_id": "domain:" + r._domain_name(workspace_id),
            "dependencies": [str(disk)],
            "metadata": {
                "workspace_id": workspace_id,
                "domain_uuid": domain.UUIDString.return_value,
                "disks": [
                    {
                        "path": str(disk),
                        "device": stat.st_dev,
                        "inode": stat.st_ino,
                        "size": stat.st_size,
                        "mtime_ns": stat.st_mtime_ns,
                        "ctime_ns": stat.st_ctime_ns,
                    }
                ],
            },
        },
        "exited",
    )
    domain.state.return_value = (libvirt.VIR_DOMAIN_RUNNING, 0)
    observed = await r.workspace_incarnation(workspace_id)
    assert observed is not None
    assert observed[1] == "running"


@pytest.mark.parametrize(
    "case", ["no domain", "foreign disk", "paused", "written while inspected"]
)
async def test_an_unsettled_or_foreign_domain_has_no_incarnation(tmp_path, case):
    r, domain, workspace_id, _disk = _incarnation_runtime(tmp_path)
    if case == "no domain":
        r.conn.listAllDomains.return_value = []
    elif case == "foreign disk":
        other = tmp_path / "other.qcow2"
        qcow(other)
        domain.XMLDesc.return_value = (
            f"<domain><devices><disk><source file='{other}'/></disk></devices></domain>"
        )
    elif case == "paused":
        domain.state.return_value = (libvirt.VIR_DOMAIN_PAUSED, 0)
    else:
        inspect = r._image_info

        async def write_then_inspect(path: Path) -> JsonObject:
            with path.open("ab") as stream:
                stream.write(b"\0")
            return await inspect(path)

        r._image_info = write_then_inspect
    assert await r.workspace_incarnation(workspace_id) is None


@pytest.mark.parametrize(
    "failure",
    [
        "libvirt offline",
        "disk missing",
        "qemu-img failed",
        "xml entities",
        "xml malformed",
    ],
)
async def test_failed_inspection_leaves_the_incarnation_unproven(tmp_path, failure):
    """libvirt, storage, XML and qemu-img failures: no incarnation, no scrub proof."""
    r, domain, workspace_id, disk = _incarnation_runtime(tmp_path)
    if failure == "libvirt offline":
        r.conn.listAllDomains.side_effect = libvirt.libvirtError("offline")
    elif failure == "disk missing":
        missing = r._cloud_init_iso_path(workspace_id)
        domain.XMLDesc.return_value = (
            f"<domain><devices><disk><source file='{disk}'/></disk>"
            f"<disk device='cdrom'><source file='{missing}'/></disk>"
            "</devices></domain>"
        )
    elif failure == "qemu-img failed":
        with disk.open("r+b") as stream:
            stream.truncate(80)
    elif failure == "xml entities":
        domain.XMLDesc.return_value = (
            '<!DOCTYPE domain [<!ENTITY disk "x">]>'
            f"<domain><devices><disk><source file='{disk}'/></disk>"
            "</devices></domain>"
        )
    else:
        domain.XMLDesc.return_value = "<domain><devices>"
    assert await r.workspace_incarnation(workspace_id) is None


async def test_unparsable_inspector_output_leaves_the_incarnation_unproven(
    tmp_path,
):
    r, _domain, workspace_id, _disk = _incarnation_runtime(tmp_path)
    r._image_info = AsyncMock(side_effect=ValueError("no JSON object"))
    assert await r.workspace_incarnation(workspace_id) is None


@pytest.mark.parametrize("failure", ["state answer", "connection bug"])
async def test_unexpected_inspection_errors_propagate(tmp_path, failure):
    """Only the listed failures mean "unproven"; anything else is a runner bug."""
    r, domain, workspace_id, _disk = _incarnation_runtime(tmp_path)
    if failure == "state answer":
        domain.state.return_value = None
        expected: type[Exception] = TypeError
    else:
        r.conn.listAllDomains.side_effect = AttributeError("no listAllDomains")
        expected = AttributeError
    with pytest.raises(expected):
        await r.workspace_incarnation(workspace_id)


async def test_a_disk_target_is_never_read_from_xml_that_declares_entities(tmp_path):
    """The capacity fallback parses the domain XML with entities refused."""
    r, domain, _ = state_runtime(tmp_path, libvirt.VIR_DOMAIN_RUNNING)
    instance_id = str(uuid.uuid4())
    qcow(r._disk_path(instance_id))
    domain.memoryStats.return_value = {}
    domain.blockInfo.side_effect = [
        libvirt.libvirtError("unknown disk vda"),
        (16 * 1024**3, 0, 0),
    ]
    domain.XMLDesc.return_value = (
        '<!DOCTYPE domain [<!ENTITY target "sda">]>'
        "<domain><devices><disk device='disk'><target dev='&target;'/></disk>"
        "</devices></domain>"
    )
    r.exec_command_wait = AsyncMock(return_value=(1, ""))
    with pytest.raises(EntitiesForbidden):
        await r.get_workspace_usage(instance_id)
    assert domain.blockInfo.call_args_list == [call("vda", 0)]
