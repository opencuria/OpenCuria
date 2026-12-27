"""Storage inventory: every disk the runner owns and every libvirt reference.

A scan walks the managed storage roots and every libvirt domain, then follows
each disk's backing chain. Anything it cannot inspect is an error that makes
the scan incomplete; deletion and cleanup only act on complete scans.
"""

from __future__ import annotations

import asyncio
import os
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from functools import cached_property
from pathlib import Path
from xml.etree.ElementTree import ParseError

import libvirt
import structlog
from defusedxml.ElementTree import fromstring as parse_xml
from typing_extensions import override

from src.runtime.base import RuntimeInventory, StorageResource
from src.runtime.json_values import JsonObject

from .host import WORKSPACE_DOMAIN_PREFIX, QemuHost, workspace_status
from .storage import storage_mutation

logger = structlog.get_logger(__name__)

#: File names in the managed roots that are (or are becoming) disks.
_DISK_SUFFIXES = (".qcow2", ".img", ".iso", ".tmp")
#: Listing failures that leave the scan incomplete (libvirt, storage, XML).
_ENUMERATION_ERRORS = (libvirt.libvirtError, OSError, ValueError, ParseError)
#: Failures of one image: unreadable or symlinked file, ``qemu-img`` failure
#: or output without the expected fields.
_INSPECTION_ERRORS = (OSError, ValueError, RuntimeError, TypeError, KeyError)
_GIB = 1024**3


def disk_sources(xml: str) -> list[Path]:
    """Absolute paths of the file-backed disks in a libvirt domain XML."""
    return [
        Path(node.attrib["file"]).absolute()
        for node in parse_xml(xml).findall("./devices/disk/source")
        if "file" in node.attrib
    ]


@dataclass(frozen=True)
class _ListedDomain:
    """One libvirt domain as read in a single listing pass."""

    name: str
    xml: str
    domain_uuid: str
    state: int


@dataclass
class _Scan:
    """State of one inventory pass."""

    #: Managed storage roots as configured and as absolute paths.
    roots: list[Path]
    absolute_roots: list[Path]
    result: RuntimeInventory = field(default_factory=RuntimeInventory)
    #: Absolute paths of every disk to inspect.
    paths: set[Path] = field(default_factory=set[Path])
    #: Disk path -> workspaces whose managed domain references it.
    workspace_disks: dict[str, set[str]] = field(default_factory=dict[str, set[str]])
    filesystem_ids: set[str] = field(default_factory=set[str])
    visited: set[str] = field(default_factory=set[str])

    @classmethod
    def over(cls, roots: list[Path]) -> _Scan:
        """Start a scan of *roots*."""
        return cls(roots=roots, absolute_roots=[root.absolute() for root in roots])

    def inspect_filesystem(self, path: Path, filesystem_id: str) -> None:
        """Record the capacity of the filesystem holding *path* once."""
        if filesystem_id in self.filesystem_ids:
            return
        self.filesystem_ids.add(filesystem_id)
        try:
            stat = os.statvfs(path)
        except OSError:
            self.result.errors.append("Filesystem inspection failed: " + str(path))
            return
        self.result.filesystems.append(
            {
                "filesystem_id": filesystem_id,
                "path": str(path),
                "capacity_bytes": stat.f_blocks * stat.f_frsize,
                "available_bytes": stat.f_bavail * stat.f_frsize,
                "used_bytes": (stat.f_blocks - stat.f_bfree) * stat.f_frsize,
            }
        )

    def collect_disk_files(self, root: Path) -> None:
        """Add every disk-like file below *root* (blocking)."""
        for directory, _, files in os.walk(
            root,
            onerror=lambda _error: self.result.errors.append("Directory unreadable"),
        ):
            for name in files:
                if name.endswith(_DISK_SUFFIXES) or ".tmp-" in name:
                    self.paths.add((Path(directory) / name).absolute())

    def record_domain(self, domain: _ListedDomain) -> None:
        """Add a domain and the disks it references (blocking: stats disks)."""
        refs = disk_sources(domain.xml)
        if domain.name.startswith(WORKSPACE_DOMAIN_PREFIX):
            workspace_id = domain.name.removeprefix(WORKSPACE_DOMAIN_PREFIX)
            for disk in refs:
                self.workspace_disks.setdefault(str(disk), set()).add(workspace_id)
            self.result.resources.append(
                _workspace_resource(domain, workspace_id, refs)
            )
        else:
            self.result.foreign_resource_count += 1
            self.result.resources.append(
                StorageResource(
                    "foreign-domain:" + domain.name,
                    "foreign_reference",
                    managed=False,
                    state=workspace_status(domain.state),
                    dependencies=[str(path) for path in refs],
                )
            )
        self.paths.update(refs)

    def stat_image(self, path: Path) -> tuple[os.stat_result, bool]:
        """Stat a disk and tell whether it has a publication marker (blocking)."""
        if any(part.is_symlink() for part in [path, *path.parents]):
            raise ValueError("Symlink")
        stat = path.stat()
        self.inspect_filesystem(path, str(stat.st_dev))
        marker = path.with_suffix(".manifest.json")
        return stat, marker.exists() or marker.is_symlink()


def _workspace_resource(
    domain: _ListedDomain, workspace_id: str, refs: list[Path]
) -> StorageResource:
    """Describe a managed workspace domain with the identity of each disk."""
    status = workspace_status(domain.state)
    disks: list[dict[str, object]] = []
    for path in refs:
        stat = path.stat()
        disks.append({"path": str(path), "device": stat.st_dev, "inode": stat.st_ino})
    return StorageResource(
        "domain:" + domain.name,
        "workspace",
        managed=True,
        state="exited" if status == "stopped" else status,
        dependencies=[str(path) for path in refs],
        metadata={
            "workspace_id": workspace_id,
            "domain_uuid": domain.domain_uuid,
            "disks": disks,
        },
    )


def _workspace_disk_owner(path: Path, owners: set[str]) -> dict[str, object]:
    """Owner metadata of a disk in the workspace disk directory."""
    if len(owners) == 1:
        return {"workspace_id": next(iter(owners))}
    if owners:
        return {}
    # Unreferenced: a creation that published its disk but no domain yet.
    try:
        workspace_id = uuid.UUID(path.stem)
    except ValueError:
        return {}
    return {"workspace_id": str(workspace_id), "partial_create": True}


def _backing_path(path: Path, info: JsonObject) -> Path | None:
    """Return the normalized backing file ``qemu-img info`` reports for *path*."""
    backing = info.get("full-backing-filename") or info.get("backing-filename")
    if not backing:
        return None
    base = Path(backing)
    if not base.is_absolute():
        base = path.parent / base
    return Path(os.path.abspath(base))


class QemuInventory(QemuHost):
    """Observe the physical storage graph the runtime owns or references."""

    @cached_property
    def _invalid_publications(self) -> set[tuple[str, str]]:
        """(path, reason) of every invalid publication already reported."""
        return set()

    def _report_invalid_publication(
        self, path: str, stat: os.stat_result, error: Exception
    ) -> None:
        """Log each distinct mismatch of a publication once per runner process."""
        evidence = (path, str(error))
        if evidence in self._invalid_publications:
            return
        self._invalid_publications.add(evidence)
        logger.warning(
            "image_publication_invalid",
            path=path,
            reason=str(error),
            size=stat.st_size,
            mtime_ns=stat.st_mtime_ns,
            ctime_ns=stat.st_ctime_ns,
        )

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

    @override
    @storage_mutation
    async def inventory(self) -> RuntimeInventory:
        """Inspect all owned directories and all libvirt disk references recursively."""
        scan = _Scan.over([self._disk_dir, *self._managed_image_roots()])
        try:
            await asyncio.to_thread(self._enumerate_resources, scan)
        except _ENUMERATION_ERRORS:
            scan.result.errors.append("Runtime/directory enumeration failed")
        for path in sorted(scan.paths):
            await self._inspect_image(scan, path, frozenset())
        scan.result.complete = not scan.result.errors
        scan.result.collected_at = datetime.now(timezone.utc).isoformat()
        return scan.result

    def _enumerate_resources(self, scan: _Scan) -> None:
        """List the disk files of every root and every domain (blocking)."""
        for root in scan.roots:
            # Build storage is created on first publication, not at runner boot.
            if root == self._build_image_dir and not root.exists():
                continue
            scan.inspect_filesystem(root, str(root.stat().st_dev))
            scan.collect_disk_files(root)
        domains = [
            _ListedDomain(d.name(), d.XMLDesc(0), d.UUIDString(), d.state()[0])
            for d in self._libvirt_conn().listAllDomains(0)
        ]
        for domain in domains:
            scan.record_domain(domain)

    async def _inspect_image(
        self, scan: _Scan, path: Path, chain: frozenset[str]
    ) -> None:
        """Add one absolute disk *path* and, recursively, its backing chain."""
        key = str(path)
        if key in chain:
            scan.result.errors.append("Backing cycle: " + key)
            return
        if key in scan.visited:
            return
        scan.visited.add(key)
        managed = any(path.is_relative_to(root) for root in scan.absolute_roots)
        resource = StorageResource(key, "disk", managed, aliases=[key])
        scan.result.resources.append(resource)
        try:
            backing = await self._describe_image(scan, path, resource)
        except _INSPECTION_ERRORS:
            scan.result.errors.append("Image inspection failed: " + key)
            return
        if backing is not None:
            resource.dependencies.append(str(backing))
            await self._inspect_image(scan, backing, chain | {key})

    async def _describe_image(
        self, scan: _Scan, path: Path, resource: StorageResource
    ) -> Path | None:
        """Fill in sizes, state and owner of a disk; return its backing file."""
        stat, has_marker = await asyncio.to_thread(scan.stat_image, path)
        resource.allocated_bytes = stat.st_blocks * 512
        resource.logical_bytes = stat.st_size
        resource.metadata = {
            "filesystem_id": str(stat.st_dev),
            "file_identity": f"{stat.st_dev}:{stat.st_ino}",
        }
        info = await self._image_info(path)
        resource.virtual_bytes = info.get("virtual-size")
        if has_marker:
            await self._classify_publication(path, resource, stat, info)
        else:
            self._classify_disk(scan, path, resource)
        return _backing_path(path, info)

    async def _classify_publication(
        self,
        path: Path,
        resource: StorageResource,
        stat: os.stat_result,
        info: JsonObject,
    ) -> None:
        """Mark a disk with a valid publication marker as a ready image."""
        try:
            manifest = await asyncio.to_thread(self._verify_publication, path, info)
            if manifest is None:
                raise ValueError("Publication marker disappeared")
        except (OSError, ValueError, TypeError) as error:
            # Readiness is not graph completeness. A damaged marker cannot
            # hide a readable image's physical dependents or block cleanup
            # of every unrelated workspace on the host.
            resource.metadata["diagnostic_code"] = "invalid_publication"
            self._report_invalid_publication(resource.resource_id, stat, error)
            return
        virtual_size = int(info["virtual-size"])
        resource.metadata = {
            **manifest,
            **resource.metadata,
            "virtual_size_bytes": virtual_size,
            "min_disk_size_gb": (virtual_size + _GIB - 1) // _GIB,
        }
        resource.state = "ready"
        resource.kind = "image"

    def _classify_disk(
        self, scan: _Scan, path: Path, resource: StorageResource
    ) -> None:
        """Attribute an unpublished disk to the workspace that owns it."""
        owners = scan.workspace_disks.get(resource.resource_id, set())
        if path.suffix == ".iso":
            # Directory placement or an arbitrary managed-domain reference is
            # not ownership. Only the exact workspace's seed path is.
            owner = next(iter(owners)) if len(owners) == 1 else None
            if (
                owner is not None
                and path == self._cloud_init_iso_path(owner).absolute()
            ):
                resource.state = "observed"
                resource.metadata.update({"workspace_id": owner, "role": "cloud_init"})
        elif path.parent == self._disk_dir:
            resource.state = "observed"
            resource.metadata.update(_workspace_disk_owner(path, owners))
        else:
            resource.state = "unknown"
