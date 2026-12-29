"""QEMU runtime test support: real qcow2 tooling without a real hypervisor."""

from __future__ import annotations

import asyncio
import uuid
import weakref
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock
from xml.etree.ElementTree import Element

import libvirt
from typing_extensions import override

from src.config import RunnerSettings
from src.runtime.base import ImageBuild
from src.runtime.qemu.guest_process import QemuGuestProcess
from src.runtime.qemu.host_commands import host_program, run_host_program
from src.runtime.qemu.runtime import QemuRuntime
from src.service import WorkspaceService


def scratch_settings(images: Path, **overrides: int) -> RunnerSettings:
    """Small guest resources and *images* as the cloud image cache."""
    return RunnerSettings.model_validate(
        {
            "qemu_image_cache_dir": str(images),
            "qemu_vcpus": 1,
            "qemu_memory_mb": 128,
            "qemu_disk_size_gb": 1,
            **overrides,
        }
    )


def xml_node(root: Element, path: str) -> Element:
    """Return the element at *path* below *root*; a missing one fails the test."""
    node = root.find(path)
    assert node is not None, path
    return node


def xml_attr(root: Element, path: str, name: str) -> str:
    """Return attribute *name* of the element at *path*; it must be present."""
    value = xml_node(root, path).get(name)
    assert value is not None, f"{path}@{name}"
    return value


class ScratchRuntime(QemuRuntime):
    """The QEMU runtime over scratch storage; ``conn`` stands in for libvirt."""

    conn: MagicMock
    #: Stands in for the host firewall guard; tests never change the host.
    guard: MagicMock

    @override
    def _libvirt_conn(self) -> libvirt.virConnect:
        return self.conn


def without_processes(runtime: QemuGuestProcess) -> None:
    """Give a runtime that was never initialized its (empty) set of processes."""
    runtime._brokers = weakref.WeakValueDictionary()
    runtime._tokens = weakref.WeakKeyDictionary()


def bare_runtime(tmp_path: Path) -> QemuRuntime:
    """A QEMU runtime with only small build settings and *tmp_path* for disks."""
    runtime = object.__new__(QemuRuntime)
    runtime._settings = RunnerSettings.model_validate(
        {
            "qemu_generalize_timeout": 5,
            "qemu_build_vcpus": 1,
            "qemu_build_memory_mb": 2048,
        }
    )
    runtime._disk_dir = tmp_path
    return runtime


def make_runtime(tmp_path: Path) -> ScratchRuntime:
    """Build a runtime over scratch storage roots with a mocked libvirt."""
    r = object.__new__(ScratchRuntime)
    r._snapshot_dir = tmp_path / "snapshots"
    r._disk_dir = tmp_path / "disks"
    r._build_image_dir = tmp_path / "base-images"
    images = tmp_path / "images"
    for directory in (r._snapshot_dir, r._disk_dir, images):
        directory.mkdir()
    r._settings = scratch_settings(images)
    r.conn = MagicMock()
    r.conn.listAllDomains.return_value = []
    r.guard = MagicMock()
    r._host_input_guard = r.guard
    return r


def host_tools(folder: Path, *names: str) -> str:
    """Install stand-ins for host programs *names* in *folder*; return it for PATH.

    For tests that fake the process start: the runtime resolves every program
    on ``PATH`` before starting it, so the name must exist there.
    """
    folder.mkdir(parents=True, exist_ok=True)
    for name in names:
        program = folder / name
        program.write_text("#!/bin/sh\nexit 0\n")
        program.chmod(0o755)
    return str(folder)


def qcow(path: Path, backing: Path | None = None) -> None:
    """Create an 8 MiB qcow2 image, optionally backed by *backing*."""
    command = [host_program("qemu-img"), "create", "-f", "qcow2"]
    if backing:
        command += ["-F", "qcow2", "-b", str(backing)]
    run_host_program([*command, str(path), "8M"], timeout=60)


def build(
    r: QemuRuntime, image_id: str | None = None
) -> asyncio.Task[dict[str, str | int]]:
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
    r._get_domain = lambda instance_id: domain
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


def source_domain(r: ScratchRuntime, workspace_id: str, disk: Path) -> MagicMock:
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
    r.conn.listAllDomains.return_value = [domain]
    domain.undefineFlags.side_effect = lambda _: (
        r.conn.listAllDomains.return_value.remove(domain)
    )
    r._get_domain = lambda instance_id: domain
    return domain


def cloud_init_domain(
    r: ScratchRuntime, workspace_id: str, disk: Path
) -> tuple[MagicMock, Path]:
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


async def incarnation(
    service: WorkspaceService, workspace_id: str
) -> dict[str, object]:
    """The current incarnation of *workspace_id*; it must be observable."""
    observed = await service.workspace_incarnation(workspace_id)
    assert observed is not None
    return observed[0]
