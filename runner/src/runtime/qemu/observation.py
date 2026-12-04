"""Runtime observation: guest listing, usage metrics and incarnations."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from pathlib import Path
from typing import Literal
from xml.etree.ElementTree import ParseError

import asyncssh
import libvirt
import structlog
from defusedxml.ElementTree import fromstring as parse_xml

from src.runtime.base import PROBE_OUTPUT_LIMIT, RuntimeWorkspaceInfo

from .guest_os import LINUX
from .host import WORKSPACE_DOMAIN_PREFIX, workspace_status
from .inventory import disk_sources
from .lifecycle import QemuLifecycle

logger = structlog.get_logger(__name__)

# Guest filesystem whose usage is reported with the VM metrics.
_GUEST_DISK_PATH = "/workspace"
_GUEST_DISK_USAGE_TIMEOUT = 5.0
#: Failures that leave a workspace's incarnation unproven: libvirt, storage,
#: domain XML or ``qemu-img``.
_INCARNATION_ERRORS = (
    libvirt.libvirtError,
    OSError,
    ValueError,
    RuntimeError,
    ParseError,
)

IncarnationState = Literal["running", "exited"]
#: Exact resource identity of a workspace and its power state.
Incarnation = tuple[dict[str, object], IncarnationState]


def _parse_df_usage(output: str) -> dict[str, int]:
    """Parse ``df -Pk`` output into guest disk byte counters.

    Returns an empty dict when no data line can be parsed.
    """
    for line in reversed(output.splitlines()):
        fields = line.split()
        if len(fields) < 6:
            continue
        try:
            total_kib, used_kib, free_kib = (int(value) for value in fields[1:4])
        except ValueError:
            continue
        return {
            "guest_disk_total_bytes": total_kib * 1024,
            "guest_disk_used_bytes": used_kib * 1024,
            "guest_disk_free_bytes": free_kib * 1024,
        }
    return {}


def _memory_kib(stats: dict[str, int], max_memory_kib: int) -> tuple[int, int]:
    """Return used and total guest memory in KiB from libvirt's statistics."""
    total = int(stats.get("actual", max_memory_kib or 0))
    unused = int(stats.get("unused", 0))
    if total > 0 and unused > 0:
        return max(total - unused, 0), total
    return int(stats.get("rss", 0)), total


def _disk_capacity(domain: libvirt.virDomain) -> int:
    """Virtual size in bytes of the guest's system disk (blocking)."""
    try:
        capacity, _, _ = domain.blockInfo("vda", 0)
    except libvirt.libvirtError:
        # Fallback for unusual bus names: read the first VM disk target.
        root = parse_xml(domain.XMLDesc(0))
        disk_target = root.find("./devices/disk[@device='disk']/target")
        target_dev = disk_target.get("dev") if disk_target is not None else None
        if not target_dev:
            return 0
        capacity, _, _ = domain.blockInfo(target_dev, 0)
    return capacity


def _disk_identity(path: Path) -> dict[str, object] | None:
    """Identity of a readable, symlink-free disk file (blocking)."""
    if any(part.is_symlink() for part in [path, *path.parents]):
        return None
    stat = path.stat()
    with path.open("rb") as stream:
        stream.read(1)
    return {
        "path": str(path),
        "device": stat.st_dev,
        "inode": stat.st_ino,
        "size": stat.st_size,
        "mtime_ns": stat.st_mtime_ns,
        "ctime_ns": stat.st_ctime_ns,
    }


@dataclass(frozen=True)
class _ObservedIncarnation:
    """One reading of a workspace domain and its disks."""

    incarnation: dict[str, object]
    state: IncarnationState
    disks: tuple[Path, ...]

    def result(self) -> Incarnation:
        """Return the identity and power state reported to the caller."""
        return self.incarnation, self.state


class QemuObservation(QemuLifecycle):
    """Report guests, their usage and the identity of each workspace."""

    async def list_workspaces(self) -> list[RuntimeWorkspaceInfo]:
        """Discover all opencuria VM workspaces."""

        def _list() -> list[tuple[str, int, str]]:
            # Never publish a partial list as authoritative absence. A domain
            # disappearing during inspection is retried by the next full scan.
            listed: list[tuple[str, int, str]] = []
            for domain in self._libvirt_conn().listAllDomains(0):
                name = domain.name()
                if not name.startswith(WORKSPACE_DOMAIN_PREFIX):
                    continue
                instance_id = name.replace(WORKSPACE_DOMAIN_PREFIX, "")
                guest_os = (
                    self._guest_cache.get(instance_id)
                    or self._read_guest_name(instance_id)
                    or LINUX
                )
                listed.append((name, domain.state()[0], guest_os))
            return listed

        domains = await asyncio.to_thread(_list)
        result: list[RuntimeWorkspaceInfo] = []
        for name, state, guest_os in domains:
            instance_id = name.replace(WORKSPACE_DOMAIN_PREFIX, "")
            result.append(
                RuntimeWorkspaceInfo(
                    workspace_id=instance_id,
                    instance_id=instance_id,
                    status=workspace_status(state),
                    name=name,
                    guest_os=guest_os,
                )
            )
        return result

    async def get_workspace_usage(self, instance_id: str) -> dict[str, int] | None:
        """Return VM usage stats for a workspace.

        Values are returned in bytes and nanoseconds so callers can derive
        percentages over time. ``disk_*`` is the allocated host space used by
        the QCOW2 overlay. Running VMs additionally report the guest
        filesystem usage of ``/workspace`` as ``guest_disk_*`` when the guest
        answers in time.
        """
        try:
            usage, running = await asyncio.to_thread(self._collect_usage, instance_id)
        except (libvirt.libvirtError, OSError):
            return None
        if running:
            usage.update(await self._guest_disk_usage(instance_id))
        return usage

    def _collect_usage(self, instance_id: str) -> tuple[dict[str, int], bool]:
        """Host-side usage counters and whether the guest runs (blocking)."""
        disk_used_bytes = self._disk_path(instance_id).stat().st_blocks * 512
        domain = self._get_domain(instance_id)
        state, _ = domain.state()
        if state != libvirt.VIR_DOMAIN_RUNNING:
            return {
                "cpu_time_ns": 0,
                "vcpu_count": 0,
                "ram_used_bytes": 0,
                "ram_total_bytes": 0,
                "disk_used_bytes": disk_used_bytes,
                "disk_total_bytes": 0,
            }, False
        # Domain info: (state, maxMemKiB, memoryKiB, nrVirtCpu, cpuTimeNs)
        info = domain.info()
        used_memory_kib, total_memory_kib = _memory_kib(
            domain.memoryStats() or {}, info[1]
        )
        return {
            "cpu_time_ns": int(info[4]),
            "vcpu_count": max(int(info[3]), 1),
            "ram_used_bytes": max(used_memory_kib, 0) * 1024,
            "ram_total_bytes": max(total_memory_kib, 0) * 1024,
            "disk_used_bytes": disk_used_bytes,
            "disk_total_bytes": max(int(_disk_capacity(domain)), 0),
        }, True

    async def _guest_disk_usage(self, instance_id: str) -> dict[str, int]:
        """Read the guest ``/workspace`` filesystem usage via ``df``.

        Best effort: a booting, unreachable or slow guest yields no values
        instead of delaying the metrics report.
        """
        try:
            exit_code, output = await asyncio.wait_for(
                self.exec_command_wait(
                    instance_id,
                    ["df", "-Pk", _GUEST_DISK_PATH],
                    max_output=PROBE_OUTPUT_LIMIT,
                ),
                timeout=_GUEST_DISK_USAGE_TIMEOUT,
            )
        except (RuntimeError, OSError, asyncssh.Error, asyncio.TimeoutError):
            return {}
        if exit_code != 0:
            return {}
        return _parse_df_usage(output)

    async def workspace_incarnation(self, workspace_id: str) -> Incarnation | None:
        """Inspect the source independently of unrelated failed capture outputs."""
        try:
            observed = await asyncio.to_thread(self._observe_incarnation, workspace_id)
            if observed is None:
                return None
            for path in observed.disks:
                await self._image_info(path)
            again = await asyncio.to_thread(self._observe_incarnation, workspace_id)
        except _INCARNATION_ERRORS:
            return None
        if again is None or again.result() != observed.result():
            return None
        return observed.result()

    def _observe_incarnation(self, workspace_id: str) -> _ObservedIncarnation | None:
        """Read the exact domain of *workspace_id* and its disks (blocking)."""
        matches = [
            d
            for d in self._libvirt_conn().listAllDomains(0)
            if d.name() == self._domain_name(workspace_id)
        ]
        if len(matches) != 1:
            return None
        domain = matches[0]
        paths = disk_sources(domain.XMLDesc(0))
        if not paths or self._disk_path(workspace_id).absolute() not in paths:
            return None
        disks: list[dict[str, object]] = []
        for path in paths:
            identity = _disk_identity(path)
            if identity is None:
                return None
            disks.append(identity)
        state, _ = domain.state()
        if state not in {libvirt.VIR_DOMAIN_RUNNING, libvirt.VIR_DOMAIN_SHUTOFF}:
            return None
        dependencies = sorted(str(path) for path in paths)
        return _ObservedIncarnation(
            {
                "runtime": "qemu",
                "resource_id": "domain:" + domain.name(),
                "dependencies": dependencies,
                "metadata": {
                    "workspace_id": workspace_id,
                    "domain_uuid": domain.UUIDString(),
                    "disks": disks,
                },
            },
            "running" if state == libvirt.VIR_DOMAIN_RUNNING else "exited",
            tuple(Path(path) for path in dependencies),
        )
