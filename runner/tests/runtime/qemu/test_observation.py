"""Hypervisor observation: listed, direct and inventory states agree; cache roots."""

import asyncio
import os
import threading
import uuid
from pathlib import Path
from unittest.mock import MagicMock

import libvirt
import pytest

from src.config import RunnerSettings
from src.runtime.qemu.runtime import QemuRuntime
from tests.support.qemu import make_runtime, qcow, state_runtime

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
