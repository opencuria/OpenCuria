"""QEMU runtime test support: real qcow2 tooling without a real hypervisor."""

from __future__ import annotations

import asyncio
import uuid
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import libvirt

from src.runtime.base import ImageBuild
from src.runtime.qemu.host_commands import host_program, run_host_program
from src.runtime.qemu.runtime import QemuRuntime


def make_runtime(tmp_path: Path) -> QemuRuntime:
    """Build a runtime over scratch storage roots with a mocked libvirt."""
    r = object.__new__(QemuRuntime)
    r._snapshot_dir = tmp_path / "snapshots"
    r._disk_dir = tmp_path / "disks"
    r._build_image_dir = tmp_path / "base-images"
    images = tmp_path / "images"
    for directory in (r._snapshot_dir, r._disk_dir, images):
        directory.mkdir()
    r._settings = SimpleNamespace(
        qemu_image_cache_dir=str(images),
        qemu_vcpus=1,
        qemu_memory_mb=128,
        qemu_disk_size_gb=1,
    )
    r._libvirt_conn = MagicMock()
    r._libvirt_conn.return_value.listAllDomains.return_value = []
    # Tests never change the host firewall.
    r._host_input_guard = MagicMock()
    return r


def qcow(path: Path, backing: Path | None = None) -> None:
    """Create an 8 MiB qcow2 image, optionally backed by *backing*."""
    command = [host_program("qemu-img"), "create", "-f", "qcow2"]
    if backing:
        command += ["-F", "qcow2", "-b", str(backing)]
    run_host_program([*command, str(path), "8M"], timeout=60)


def build(r: QemuRuntime, image_id: str | None = None) -> asyncio.Task:
    """Start one independently identifiable image build as a task."""
    image_id = image_id or str(uuid.uuid4())
    return asyncio.create_task(
        r.build_image(
            ImageBuild(
                base_distro="ubuntu:24.04",
                init_script="#!/bin/bash\ntrue\n",
                image_path=str(r._build_image_dir / f"{image_id}.qcow2"),
                operation_id=str(uuid.uuid4()),
                image_instance_id=image_id,
            )
        )
    )


def state_runtime(tmp_path: Path, state: int):
    """Runtime with one mocked domain whose power actions update its state."""
    r = make_runtime(tmp_path)
    current = [state]
    domain = MagicMock()
    domain.state.side_effect = lambda: (current[0], 0)
    domain.info.return_value = (state, 128 * 1024, 128 * 1024, 1, 0)
    r._get_domain = lambda _: domain
    r._invalidate_ssh = AsyncMock()
    r._wait_for_ssh = AsyncMock()
    for action in (domain.create, domain.resume, domain.pMWakeup):
        action.side_effect = lambda *args: current.__setitem__(
            0, libvirt.VIR_DOMAIN_RUNNING
        )
    for action in (domain.destroy, domain.shutdown):
        action.side_effect = lambda *args: current.__setitem__(
            0, libvirt.VIR_DOMAIN_SHUTOFF
        )
    return r, domain, current


def source_domain(r: QemuRuntime, workspace_id: str, disk: Path) -> MagicMock:
    """Register one stopped, persistent workspace domain that uses *disk*."""
    domain = MagicMock()
    domain.name.return_value = r._domain_name(workspace_id)
    domain.UUIDString.return_value = str(uuid.uuid4())
    domain.XMLDesc.return_value = (
        f"<domain><devices><disk device='disk'><source file='{disk}'/>"
        "</disk></devices></domain>"
    )
    domain.state.return_value = (libvirt.VIR_DOMAIN_SHUTOFF, 0)
    domain.isActive.return_value = False
    domain.isPersistent.return_value = True
    r._libvirt_conn.return_value.listAllDomains.return_value = [domain]
    domain.undefineFlags.side_effect = lambda _: (
        r._libvirt_conn.return_value.listAllDomains.return_value.remove(domain)
    )
    r._get_domain = lambda _: domain
    return domain


def cloud_init_domain(r: QemuRuntime, workspace_id: str, disk: Path):
    """Like :func:`source_domain`, with the cloud-init seed CD-ROM attached."""
    domain = source_domain(r, workspace_id, disk)
    iso = r._cloud_init_iso_path(workspace_id)
    iso.write_bytes(b"cloud-init seed" + bytes(2048))
    domain.XMLDesc.return_value = (
        f"<domain><devices><disk device='disk'><source file='{disk}'/>"
        f"</disk><disk device='cdrom'><source file='{iso}'/>"
        "</disk></devices></domain>"
    )
    return domain, iso
