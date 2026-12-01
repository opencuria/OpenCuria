"""Runtime observation: guest listing, usage metrics, incarnations, inventory."""

from __future__ import annotations

import asyncio
import os
import uuid
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from pathlib import Path

import asyncssh
import libvirt
import structlog

from ..base import (
    PROBE_OUTPUT_LIMIT,
    RuntimeInventory,
    RuntimeWorkspaceInfo,
    StorageResource,
)
from .guest_os import LINUX
from .host import workspace_status
from .lifecycle import QemuLifecycle
from .storage import storage_mutation

logger = structlog.get_logger(__name__)

# Guest filesystem whose usage is reported with the VM metrics.
_GUEST_DISK_PATH = "/workspace"
_GUEST_DISK_USAGE_TIMEOUT = 5.0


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


class QemuObservation(QemuLifecycle):
    """Report guests, their usage and every storage resource the runner owns."""

    async def list_workspaces(self) -> list[RuntimeWorkspaceInfo]:
        """Discover all opencuria VM workspaces."""
        result: list[RuntimeWorkspaceInfo] = []

        def _list() -> list[tuple[str, int, str]]:
            # Never publish a partial list as authoritative absence. A domain
            # disappearing during inspection is retried by the next full scan.
            listed = []
            for domain in self._libvirt_conn().listAllDomains(0):
                name = domain.name()
                if not name.startswith("opencuria-workspace-"):
                    continue
                instance_id = name.replace("opencuria-workspace-", "")
                guest_os = (
                    self._guest_cache.get(instance_id)
                    or self._read_guest_name(instance_id)
                    or LINUX
                )
                listed.append((name, domain.state()[0], guest_os))
            return listed

        domains = await asyncio.to_thread(_list)

        for name, state, guest_os in domains:
            instance_id = name.replace("opencuria-workspace-", "")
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

        def _collect() -> tuple[dict[str, int], bool]:
            disk_stat = self._disk_path(instance_id).stat()
            disk_used_bytes = disk_stat.st_blocks * 512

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
            vcpu_count = max(int(info[3]), 1)
            cpu_time_ns = int(info[4])

            memory_stats = domain.memoryStats() or {}
            total_memory_kib = int(memory_stats.get("actual", info[1] or 0))
            rss_memory_kib = int(memory_stats.get("rss", 0))
            unused_memory_kib = int(memory_stats.get("unused", 0))
            if total_memory_kib > 0 and unused_memory_kib > 0:
                used_memory_kib = max(total_memory_kib - unused_memory_kib, 0)
            else:
                used_memory_kib = rss_memory_kib

            disk_capacity_bytes = 0
            try:
                disk_capacity_bytes, _, _ = domain.blockInfo("vda", 0)
            except libvirt.libvirtError:
                # Fallback for unusual bus names: read the first VM disk target.
                xml = domain.XMLDesc(0)
                root = ET.fromstring(xml)
                disk_target = root.find("./devices/disk[@device='disk']/target")
                target_dev = disk_target.get("dev") if disk_target is not None else None
                if target_dev:
                    disk_capacity_bytes, _, _ = domain.blockInfo(target_dev, 0)

            return {
                "cpu_time_ns": cpu_time_ns,
                "vcpu_count": vcpu_count,
                "ram_used_bytes": max(used_memory_kib, 0) * 1024,
                "ram_total_bytes": max(total_memory_kib, 0) * 1024,
                "disk_used_bytes": disk_used_bytes,
                "disk_total_bytes": max(int(disk_capacity_bytes), 0),
            }, True

        try:
            usage, running = await asyncio.to_thread(_collect)
        except (libvirt.libvirtError, OSError):
            return None
        if running:
            usage.update(await self._guest_disk_usage(instance_id))
        return usage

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

    async def _assert_workspace_resources_unconsumed(self, instance_id: str) -> None:
        """Fence every file we unlink, before destroy and again before cleanup."""
        scan = await self.inventory()
        if not scan.complete:
            raise RuntimeError("Incomplete inventory blocks workspace deletion")
        owned_paths = {
            str(self._disk_path(instance_id).absolute()),
            str(self._cloud_init_iso_path(instance_id).absolute()),
        }
        own_domain = "domain:" + self._domain_name(instance_id)
        if any(
            owned_paths.intersection(resource.dependencies)
            and resource.resource_id != own_domain
            for resource in scan.resources
        ):
            raise RuntimeError("Workspace storage has physical dependents; retained")

    async def workspace_incarnation(self, workspace_id: str) -> tuple[dict, str] | None:
        """Inspect the source independently of unrelated failed capture outputs."""

        def observe():
            matches = [
                d
                for d in self._libvirt_conn().listAllDomains(0)
                if d.name() == self._domain_name(workspace_id)
            ]
            if len(matches) != 1:
                return None
            domain = matches[0]
            root = ET.fromstring(domain.XMLDesc(0))
            paths = [
                Path(n.attrib["file"]).absolute()
                for n in root.findall("./devices/disk/source")
                if "file" in n.attrib
            ]
            if not paths or self._disk_path(workspace_id).absolute() not in paths:
                return None
            disks = []
            for path in paths:
                if any(p.is_symlink() for p in [path, *path.parents]):
                    return None
                stat = path.stat()
                with path.open("rb") as stream:
                    stream.read(1)
                disks.append(
                    {
                        "path": str(path),
                        "device": stat.st_dev,
                        "inode": stat.st_ino,
                        "size": stat.st_size,
                        "mtime_ns": stat.st_mtime_ns,
                        "ctime_ns": stat.st_ctime_ns,
                    }
                )
            state, _ = domain.state()
            if state not in {libvirt.VIR_DOMAIN_RUNNING, libvirt.VIR_DOMAIN_SHUTOFF}:
                return None
            return (
                {
                    "runtime": "qemu",
                    "resource_id": "domain:" + domain.name(),
                    "dependencies": sorted(str(p) for p in paths),
                    "metadata": {
                        "workspace_id": workspace_id,
                        "domain_uuid": domain.UUIDString(),
                        "disks": disks,
                    },
                },
                "running" if state == libvirt.VIR_DOMAIN_RUNNING else "exited",
            )

        try:
            result = await asyncio.to_thread(observe)
            if result:
                for path in result[0]["dependencies"]:
                    await self._image_info(Path(path))
                if await asyncio.to_thread(observe) != result:
                    return None
            return result
        except Exception:
            return None

    def _report_invalid_publication(
        self, path: str, stat: os.stat_result, error: Exception
    ) -> None:
        """Log each distinct mismatch of a publication once per runner process."""
        reported = self.__dict__.setdefault("_invalid_publications", set())
        evidence = (path, str(error))
        if evidence in reported:
            return
        reported.add(evidence)
        logger.warning(
            "image_publication_invalid",
            path=path,
            reason=str(error),
            size=stat.st_size,
            mtime_ns=stat.st_mtime_ns,
            ctime_ns=stat.st_ctime_ns,
        )

    @storage_mutation
    async def inventory(self) -> RuntimeInventory:
        """Inspect all owned directories and all libvirt disk references recursively."""
        import xml.etree.ElementTree as ET

        scan = RuntimeInventory()
        paths: set[Path] = set()
        workspace_disks: dict[str, set[str]] = {}
        roots = [self._disk_dir, *self._managed_image_roots()]
        filesystem_ids: set[str] = set()

        def inspect_filesystem(path: Path, filesystem_id: str) -> None:
            if filesystem_id in filesystem_ids:
                return
            filesystem_ids.add(filesystem_id)
            try:
                stat = os.statvfs(path)
                scan.filesystems.append(
                    {
                        "filesystem_id": filesystem_id,
                        "path": str(path),
                        "capacity_bytes": stat.f_blocks * stat.f_frsize,
                        "available_bytes": stat.f_bavail * stat.f_frsize,
                        "used_bytes": (stat.f_blocks - stat.f_bfree) * stat.f_frsize,
                    }
                )
            except OSError:
                scan.errors.append("Filesystem inspection failed: " + str(path))

        def enumerate_resources() -> None:
            for root in roots:
                # Build storage is created on first publication, not at runner boot.
                if root == self._build_image_dir:
                    if not root.exists():
                        continue
                inspect_filesystem(root, str(root.stat().st_dev))
                for directory, _, files in os.walk(
                    root, onerror=lambda e: scan.errors.append("Directory unreadable")
                ):
                    for name in files:
                        path = Path(directory) / name
                        if (
                            name.endswith((".qcow2", ".img", ".iso", ".tmp"))
                            or ".tmp-" in name
                        ):
                            paths.add(path.absolute())

            def domains():
                return [
                    (d.name(), d.XMLDesc(0), d.UUIDString(), d.state()[0])
                    for d in self._libvirt_conn().listAllDomains(0)
                ]

            for name, xml, domain_uuid, state in domains():
                refs = [
                    Path(n.attrib["file"]).absolute()
                    for n in ET.fromstring(xml).findall("./devices/disk/source")
                    if "file" in n.attrib
                ]
                managed = name.startswith("opencuria-workspace-")
                if managed:
                    for disk in refs:
                        workspace_disks.setdefault(str(disk), set()).add(
                            name.removeprefix("opencuria-workspace-")
                        )
                    scan.resources.append(
                        StorageResource(
                            "domain:" + name,
                            "workspace",
                            True,
                            state=(
                                "exited"
                                if workspace_status(state) == "stopped"
                                else workspace_status(state)
                            ),
                            dependencies=[str(p) for p in refs],
                            metadata={
                                "workspace_id": name.removeprefix(
                                    "opencuria-workspace-"
                                ),
                                "domain_uuid": domain_uuid,
                                "disks": [
                                    {
                                        "path": str(p),
                                        "device": p.stat().st_dev,
                                        "inode": p.stat().st_ino,
                                    }
                                    for p in refs
                                ],
                            },
                        )
                    )
                else:
                    scan.foreign_resource_count += 1
                    scan.resources.append(
                        StorageResource(
                            "foreign-domain:" + name,
                            "foreign_reference",
                            False,
                            dependencies=[str(p) for p in refs],
                        )
                    )
                paths.update(refs)

        try:
            await asyncio.to_thread(enumerate_resources)
        except Exception:
            scan.errors.append("Runtime/directory enumeration failed")
        visited: dict[str, StorageResource] = {}

        async def inspect(path: Path, chain: set[str]):
            key = str(path.absolute())
            if key in chain:
                scan.errors.append("Backing cycle: " + key)
                return
            if key in visited:
                return
            managed = any(path.is_relative_to(root.absolute()) for root in roots)
            resource = StorageResource(key, "disk", managed, aliases=[key])
            visited[key] = resource
            scan.resources.append(resource)
            try:

                def inspect_file():
                    if any(p.is_symlink() for p in [path, *path.parents]):
                        raise ValueError("Symlink")
                    stat = path.stat()
                    inspect_filesystem(path, str(stat.st_dev))
                    marker = path.with_suffix(".manifest.json")
                    return stat, marker.exists() or marker.is_symlink()

                stat, has_marker = await asyncio.to_thread(inspect_file)
                resource.allocated_bytes = stat.st_blocks * 512
                resource.logical_bytes = stat.st_size
                resource.metadata = {
                    "filesystem_id": str(stat.st_dev),
                    "file_identity": f"{stat.st_dev}:{stat.st_ino}",
                }
                info = await self._image_info(path)
                resource.virtual_bytes = info.get("virtual-size")
                if has_marker:
                    try:
                        manifest = await asyncio.to_thread(
                            self._verify_publication, path, info
                        )
                        if manifest is None:
                            raise ValueError("Publication marker disappeared")
                    except (OSError, ValueError, TypeError) as error:
                        # Readiness is not graph completeness. A damaged marker
                        # cannot hide a readable image's physical dependents or
                        # block cleanup of every unrelated workspace on the host.
                        resource.metadata["diagnostic_code"] = "invalid_publication"
                        self._report_invalid_publication(key, stat, error)
                    else:
                        resource.metadata = {
                            **manifest,
                            **resource.metadata,
                            "virtual_size_bytes": int(info["virtual-size"]),
                            "min_disk_size_gb": (
                                int(info["virtual-size"]) + 1024**3 - 1
                            )
                            // 1024**3,
                        }
                        resource.state = "ready"
                        resource.kind = "image"
                elif path.suffix == ".iso":
                    # Directory placement or an arbitrary managed-domain reference
                    # is not ownership. Only the exact workspace's seed path is.
                    owners = workspace_disks.get(key, set())
                    if len(owners) == 1:
                        owner = next(iter(owners))
                        if path == self._cloud_init_iso_path(owner).absolute():
                            resource.state = "observed"
                            resource.metadata.update(
                                {
                                    "workspace_id": owner,
                                    "role": "cloud_init",
                                }
                            )
                elif path.parent == self._disk_dir:
                    resource.state = "observed"
                    owners = workspace_disks.get(key, set())
                    if len(owners) == 1:
                        resource.metadata.update({"workspace_id": next(iter(owners))})
                    elif not owners:
                        try:
                            resource.metadata.update(
                                {
                                    "workspace_id": str(uuid.UUID(path.stem)),
                                    "partial_create": True,
                                }
                            )
                        except ValueError:
                            pass
                else:
                    resource.state = "unknown"
                backing = info.get("full-backing-filename") or info.get(
                    "backing-filename"
                )
                if backing:
                    base = Path(backing)
                    if not base.is_absolute():
                        base = path.parent / base
                    import os

                    base = Path(os.path.abspath(base))
                    resource.dependencies.append(str(base))
                    await inspect(base, chain | {key})
            except Exception:
                scan.errors.append("Image inspection failed: " + key)

        for path in sorted(paths):
            await inspect(path, set())
        scan.complete = not scan.errors

        scan.collected_at = datetime.now(timezone.utc).isoformat()
        return scan
