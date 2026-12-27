"""Libvirt host access: connection, domain XML, storage paths and guest OS."""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import re
import stat
import threading
import xml.etree.ElementTree as ET
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from functools import cached_property
from pathlib import Path
from typing import BinaryIO

import libvirt
import structlog
from defusedxml.ElementTree import fromstring as parse_xml
from typing_extensions import override

from src.config import RunnerSettings
from src.runtime.base import RuntimeBackend
from src.runtime.diagnostics import IMAGE_INVALID, OperationRejectedError
from src.runtime.json_values import JsonObject, is_json_object

from .guest_os import (
    GUEST_OS_VALUES,
    LINUX,
    METADATA_NS,
    GuestOS,
    guest_for,
    validate_guest_os,
)
from .host_commands import host_program, run_host_program, run_tool_status
from .host_input_guard import HostInputGuard
from .network_filter import GuestNetwork, interface_xml
from .storage import ensure_directory, restrict_tree, sha256_digest
from .verified_digests import PublicationDigest, VerifiedDigests
from .windows_media import WindowsMedia

logger = structlog.get_logger(__name__)


#: Name prefix of the libvirt domains of workspaces; the instance ID follows.
WORKSPACE_DOMAIN_PREFIX = "opencuria-workspace-"


def workspace_status(state: int) -> str:
    """Normalize every libvirt power state without implying guest usability."""
    return {
        libvirt.VIR_DOMAIN_RUNNING: "running",
        libvirt.VIR_DOMAIN_BLOCKED: "running",
        libvirt.VIR_DOMAIN_PAUSED: "paused",
        libvirt.VIR_DOMAIN_SHUTDOWN: "stopping",
        libvirt.VIR_DOMAIN_SHUTOFF: "stopped",
        libvirt.VIR_DOMAIN_CRASHED: "failed",
        libvirt.VIR_DOMAIN_PMSUSPENDED: "suspended",
    }.get(state, "unknown")


#: libvirt releases (``virConnect.getLibVersion`` encoding) that added features
#: of non-Linux guests; older hosts such as Ubuntu 22.04 (8.0) run without them.
LIBVIRT_RESET_NVRAM = 8_001_000
LIBVIRT_QEMU_VDAGENT = 8_004_000


def start_with_fresh_nvram(conn: libvirt.virConnect, domain: libvirt.virDomain) -> None:
    """Start a newly defined domain from the firmware variable template (blocking).

    libvirt before 8.1 cannot reset NVRAM on start. A new definition still
    starts from the template there: the runner always undefines with
    ``VIR_DOMAIN_UNDEFINE_NVRAM``, so no variables survive a former domain.
    """
    flag = getattr(libvirt, "VIR_DOMAIN_START_RESET_NVRAM", None)
    if flag is not None and conn.getLibVersion() >= LIBVIRT_RESET_NVRAM:
        domain.createWithFlags(flag)
    else:
        domain.create()


async def wait_shut_off(
    domain: libvirt.virDomain,
    deadline: float,
    overdue: Exception,
    *,
    interval: float,
    on_poll: Callable[[], Awaitable[None]] | None = None,
) -> None:
    """Poll until *domain* is shut off; past *deadline* destroy it, raise *overdue*.

    *deadline* is a time of the running event loop's clock. *on_poll* runs
    after every poll that found the guest still running.
    """
    loop = asyncio.get_running_loop()
    while (await asyncio.to_thread(domain.state))[0] != libvirt.VIR_DOMAIN_SHUTOFF:
        if loop.time() > deadline:
            with contextlib.suppress(libvirt.libvirtError):
                await asyncio.to_thread(domain.destroy)
            raise overdue
        if on_poll is not None:
            await on_poll()
        await asyncio.sleep(interval)


def _file_signature(value: os.stat_result) -> tuple[int, ...]:
    """Return the file identity a cached publication digest stays valid for."""
    return (
        value.st_dev,
        value.st_ino,
        value.st_size,
        value.st_mtime_ns,
        value.st_ctime_ns,
    )


def _hash_publication(
    stream: BinaryIO, stopped: threading.Event, *, stored: bool
) -> str:
    """Hash an opened publication; ``stored`` reads past the page cache."""
    if stored:
        # Clean pages only: publications are flushed and read-only.
        os.posix_fadvise(stream.fileno(), 0, 0, os.POSIX_FADV_DONTNEED)
    return sha256_digest(stream, stopped)


@dataclass(frozen=True)
class DomainSpec:
    """What a workspace domain consists of (see ``build_domain_xml``)."""

    name: str
    vcpus: int
    memory_mb: int
    disk_path: str
    cloud_init_iso: str
    #: The guest's isolated network; ``None`` defines a guest without NIC.
    network: GuestNetwork | None
    guest: GuestOS | None = None
    serial_log: str | None = None
    vdagent: bool = True


def build_domain_xml(spec: DomainSpec) -> str:
    """Build a libvirt domain XML definition.

    Each VM is connected to its own dedicated isolated network (created by
    ``QemuRuntime._create_workspace_network``) through the workspace egress
    filter; ``network=None`` defines a guest without any NIC. No MAC address
    is pinned: Linux guests configure their static IP from the seed, Windows
    guests lease the same address via DHCP. Guest-specific firmware and
    devices come from ``guest``; a Linux definition is unchanged.
    """
    xml = _base_domain_xml(spec)
    guest = spec.guest
    if guest is None or guest.name == LINUX:
        return xml
    root = parse_xml(xml)
    guest.customize_domain(
        root, vcpus=spec.vcpus, serial_log=spec.serial_log or "", vdagent=spec.vdagent
    )
    owner = root.find(f"./metadata/{{{METADATA_NS}}}workspace")
    if owner is None:
        raise RuntimeError("Domain definition lacks its workspace metadata")
    ET.SubElement(owner, f"{{{METADATA_NS}}}guest-os").text = guest.name
    ET.register_namespace("opencuria", METADATA_NS)
    return ET.tostring(root, encoding="unicode")


def _base_domain_xml(spec: DomainSpec) -> str:
    """Return the guest-independent domain definition."""
    name, vcpus, disk_path, cloud_init_iso = (
        spec.name,
        spec.vcpus,
        spec.disk_path,
        spec.cloud_init_iso,
    )
    memory_kb = spec.memory_mb * 1024
    interface = interface_xml(spec.network) if spec.network else ""
    workspace_id = name.replace(WORKSPACE_DOMAIN_PREFIX, "")
    return f"""\
<domain type='kvm'>
  <name>{name}</name>
  <memory unit='KiB'>{memory_kb}</memory>
  <vcpu placement='static'>{vcpus}</vcpu>
  <os>
    <type arch='x86_64' machine='q35'>hvm</type>
    <boot dev='hd'/>
  </os>
  <features>
    <acpi/>
    <apic/>
  </features>
  <cpu mode='host-passthrough'/>
  <clock offset='utc'/>
  <devices>
    <disk type='file' device='disk'>
      <driver name='qemu' type='qcow2' discard='unmap'/>
      <source file='{disk_path}'/>
      <target dev='vda' bus='virtio'/>
    </disk>
    <disk type='file' device='cdrom'>
      <driver name='qemu' type='raw'/>
      <source file='{cloud_init_iso}'/>
      <target dev='sda' bus='sata'/>
      <readonly/>
    </disk>
{interface}    <serial type='pty'>
      <target port='0'/>
    </serial>
    <console type='pty'>
      <target type='serial' port='0'/>
    </console>
    <channel type='unix'>
      <target type='virtio' name='org.qemu.guest_agent.0'/>
    </channel>
    <memballoon model='virtio' freePageReporting='on'/>
  </devices>
  <metadata>
    <opencuria:workspace xmlns:opencuria='https://opencuria.dev/libvirt'>
      <opencuria:workspace-id>{workspace_id}</opencuria:workspace-id>
    </opencuria:workspace>
  </metadata>
</domain>
"""


def _drop_libvirt_error_report(_context: object, _error: object) -> None:
    """Replace libvirt's default error report on stderr; the error still raises."""


class QemuHost(RuntimeBackend):
    """Own the libvirt connection, host storage layout and guest OS records.

    The root of the QEMU runtime's responsibilities (``QemuRuntime`` composes
    them); each builds on the runtime contract of ``RuntimeBackend``.
    """

    #: Published image builds; created on first publication, not at boot.
    #: Publication path sent by the control plane; distinct from the cloud
    #: image cache.
    _build_image_dir: Path = Path("/var/lib/opencuria/base-images")
    _verified_digests: VerifiedDigests | None = None

    def __init__(self, settings: RunnerSettings) -> None:
        self._verified_digests = VerifiedDigests(settings.state_dir)
        self._publication_hash_cache = self._verified_digests.known()
        self._publication_hash_lock = threading.Lock()
        self._settings = settings
        self._conn: libvirt.virConnect | None = None
        self._host_input_guard = HostInputGuard()
        self._disk_dir = Path(settings.qemu_disk_dir)
        self._snapshot_dir = Path(settings.qemu_snapshot_dir)
        for directory in (
            self._disk_dir,
            self._snapshot_dir,
            Path(settings.qemu_image_cache_dir),
        ):
            self._ensure_host_directory(
                directory,
                writable_hint=(
                    f"sudo install -d -o $USER -g $USER -m 711 '{directory}'"
                ),
            )
        self._restrict_host_storage()

        # Load or generate SSH keypair for VM access
        self._ssh_key_path = Path(
            settings.qemu_ssh_key_path or str(self._disk_dir / "opencuria-qemu-key")
        )
        self._ssh_user = settings.qemu_ssh_user
        self._ssh_timeout = settings.qemu_ssh_timeout
        # In-memory TOFU host-key cache: instance_id -> "ip keytype keydata"
        # (known_hosts line format).  Populated on first SSH connect and
        # persisted to disk so it survives runner restarts.
        self._host_key_cache: dict[str, str] = {}
        self._ensure_ssh_keypair()

    def _ensure_ssh_keypair(self) -> None:
        """Generate an Ed25519 SSH keypair if it doesn't exist."""
        if not self._ssh_key_path.exists():
            self._ssh_key_path.parent.mkdir(parents=True, exist_ok=True)
            run_host_program(
                [
                    host_program("ssh-keygen"),
                    "-t",
                    "ed25519",
                    "-f",
                    str(self._ssh_key_path),
                    "-N",
                    "",  # no passphrase
                    "-C",
                    "opencuria-qemu-runtime",
                ],
                timeout=60,
            )
            logger.info("ssh_keypair_generated", path=str(self._ssh_key_path))

    def _ensure_host_directory(
        self, path: Path, *, writable_hint: str | None = None
    ) -> None:
        """Ensure a storage directory exists; QEMU may traverse, others not list."""
        try:
            ensure_directory(path)
        except PermissionError as exc:
            hint = writable_hint or f"sudo install -d -m 711 '{path}'"
            raise RuntimeError(
                f"Missing permissions for QEMU host directory '{path}'. Run: {hint}"
            ) from exc

    def _restrict_host_storage(self) -> None:
        """Close group and other access below the storage roots on start.

        Files are created owner-only; this pass also covers files written
        outside the runner's umask, including the build directory.
        """
        changed = 0
        for root in dict.fromkeys([self._disk_dir, *self._managed_image_roots()]):
            if root.is_dir():
                self._ensure_host_directory(root)
                changed += restrict_tree(root)
        if changed:
            logger.info("host_storage_permissions_restricted", entries=changed)

    def _get_ssh_public_key(self) -> str:
        """Read the SSH public key."""
        pub_path = self._ssh_key_path.with_suffix(self._ssh_key_path.suffix + ".pub")
        return pub_path.read_text().strip()

    def _libvirt_conn(self) -> libvirt.virConnect:
        """Get or create the libvirt connection."""
        if self._conn is None or not self._conn.isAlive():
            # Errors reach callers as libvirtError; the C library would also
            # print each one (e.g. an expected "Domain not found") to stderr.
            libvirt.registerErrorHandler(_drop_libvirt_error_report, None)
            self._conn = libvirt.open("qemu:///system")
        return self._conn

    async def _libvirt_at_least(self, version: int) -> bool:
        """Whether the host's libvirt is at least ``version`` (``getLibVersion``)."""
        current = await asyncio.to_thread(lambda: self._libvirt_conn().getLibVersion())
        return current >= version

    def _domain_name(self, instance_id: str) -> str:
        """Canonical libvirt domain name for a workspace."""
        return WORKSPACE_DOMAIN_PREFIX + instance_id

    def _disk_path(self, instance_id: str) -> Path:
        """Path to the QCOW2 overlay disk for a workspace."""
        return self._disk_dir / f"{instance_id}.qcow2"

    def _cloud_init_iso_path(self, instance_id: str) -> Path:
        """Path to the cloud-init ISO for a workspace."""
        return self._disk_dir / f"{instance_id}-cloud-init.iso"

    @cached_property
    def _guest_cache(self) -> dict[str, str]:
        """instance_id -> guest OS recorded in the domain metadata."""
        return {}

    @cached_property
    def _windows(self) -> WindowsMedia:
        """Windows installation media of this runner."""
        return WindowsMedia(self._settings)

    @cached_property
    def _inspections_stopped(self) -> threading.Event:
        """Set once the runner stops: no image is hashed any more."""
        return threading.Event()

    @override
    def stop_inspections(self) -> None:
        """Let go of the images that an inventory hashes."""
        self._inspections_stopped.set()

    def _serial_log_path(self, instance_id: str) -> Path:
        """Path of the guest's COM1 log (Windows bootstrap and generalize results)."""
        return self._disk_dir / f"{instance_id}-serial.log"

    def _host_key_file(self, instance_id: str) -> Path:
        """Path to the persisted known-hosts entry for this workspace's VM."""
        return self._disk_dir / f"opencuria-hostkey-{instance_id}"

    def _workspace_owned_paths(self, instance_id: str) -> tuple[Path, ...]:
        """Every host file a workspace owns besides libvirt-managed state."""
        disk = self._disk_path(instance_id)
        return (
            disk,
            # A hard stop while the disk was created leaves another link to it.
            *disk.parent.glob(f"{disk.name}.tmp-*"),
            self._cloud_init_iso_path(instance_id),
            self._disk_dir / f"{instance_id}-cloud-init",
            self._host_key_file(instance_id),
            self._serial_log_path(instance_id),
        )

    def _read_guest_name(self, instance_id: str) -> str | None:
        """Read the guest OS from the domain metadata; ``None`` if unreadable."""
        try:
            return self._guest_name_of(self._get_domain(instance_id))
        except Exception:
            logger.warning(
                "qemu_guest_os_unreadable", instance_id=instance_id, exc_info=True
            )
            return None

    @staticmethod
    def _guest_name_of(domain: libvirt.virDomain) -> str | None:
        """Return a domain's recorded guest OS; domains without one are Linux."""
        try:
            root = parse_xml(domain.XMLDesc(0))
        except (libvirt.libvirtError, ET.ParseError, TypeError, ValueError):
            return None
        name = root.findtext(
            f"./metadata/{{{METADATA_NS}}}workspace/{{{METADATA_NS}}}guest-os"
        )
        if name is None:
            return LINUX
        return name if name in GUEST_OS_VALUES else None

    async def _resolve_guest(self, instance_id: str) -> GuestOS:
        """Return a guest's strategy without blocking the event loop.

        Only a successfully read value is cached; an unreadable domain is
        treated as Linux for this call.
        """
        cached = self._guest_cache.get(instance_id)
        if cached is None:
            name = await asyncio.to_thread(self._read_guest_name, instance_id)
            if name not in GUEST_OS_VALUES:
                return guest_for(LINUX)
            cached = self._guest_cache[instance_id] = name
        return guest_for(cached)

    def _image_guest(self, image: Path, expected: str | None = None) -> GuestOS:
        """Return the guest OS a published image records (default Linux).

        An explicit ``expected`` value from the control plane must agree.
        """
        marker = image.with_suffix(".manifest.json")
        recorded = LINUX
        if marker.exists():
            try:
                recorded = validate_guest_os(
                    json.loads(marker.read_text()).get("guest_os") or LINUX
                )
            except (ValueError, OSError, AttributeError) as exc:
                raise OperationRejectedError(
                    IMAGE_INVALID, "Image manifest records an unknown guest OS"
                ) from exc
        if expected is not None and validate_guest_os(expected) != recorded:
            raise OperationRejectedError(
                IMAGE_INVALID, "Image guest OS does not match the request"
            )
        return guest_for(recorded)

    def _cached_publication_digest(
        self, key: str, signature: tuple[int, ...], *, stored: bool
    ) -> PublicationDigest | None:
        """Return the cached digest of an unchanged file that answers the request."""
        cached = self._publication_hash_cache.get(key)
        if cached is None or cached.signature != signature:
            return None
        return cached if cached.stored or not stored else None

    def _publication_digest(self, path: Path, *, stored: bool = False) -> str:
        """Cache content verification only for unchanged regular publications.

        Open without following symlinks and compare descriptor/path stat before
        and after reading. ctime prevents same-size/mtime replacement reuse.
        No cache is used for active workspace disks or mutable image info.
        ``stored`` asks for the bytes storage holds: the file's clean pages are
        dropped before hashing, unless the cache holds such a digest already.
        """
        # Initialized lazily for runtimes constructed without __init__ in tests.
        if not hasattr(self, "_publication_hash_lock"):
            self._publication_hash_cache = {}
            self._publication_hash_lock = threading.Lock()
        with self._publication_hash_lock:
            before = path.stat(follow_symlinks=False)
            if not stat.S_ISREG(before.st_mode):
                raise ValueError("Publication is not a regular file")
            key = str(path.absolute())
            signature = _file_signature(before)
            entry = self._cached_publication_digest(key, signature, stored=stored)
            fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
            with os.fdopen(fd, "rb") as stream:
                opened = os.fstat(stream.fileno())
                if (
                    not stat.S_ISREG(opened.st_mode)
                    or _file_signature(opened) != signature
                ):
                    raise ValueError("Publication changed during inspection")
                if entry is None:
                    digest = _hash_publication(
                        stream, self._inspections_stopped, stored=stored
                    )
                    entry = PublicationDigest(signature, digest, stored)
                if (
                    _file_signature(os.fstat(stream.fileno())) != signature
                    or _file_signature(path.stat(follow_symlinks=False)) != signature
                ):
                    self._publication_hash_cache.pop(key, None)
                    raise ValueError("Publication changed during verification")
            # Bound memory even if an operator creates many immutable images.
            if len(self._publication_hash_cache) >= 1024:
                self._publication_hash_cache.clear()
            self._publication_hash_cache[key] = entry
            return entry.sha256

    def _confirmed_publication_digest(self, path: Path, expected: object) -> str:
        """Return *path*'s digest; one that differs from *expected* is read twice.

        A single misread (a flipped bit on a host without ECC memory) must not
        retire an intact image for good: a mismatch counts only if the bytes
        storage holds differ too. A file that really changed fails both reads.
        """
        digest = self._publication_digest(path)
        if digest == expected:
            return digest
        confirmed = self._publication_digest(path, stored=True)
        if confirmed == expected:
            logger.warning(
                "image_publication_misread",
                path=str(path),
                misread_sha256=digest,
                sha256=confirmed,
            )
        return confirmed

    def _verify_publication(self, path: Path, info: JsonObject) -> JsonObject | None:
        """Return the manifest of a publication that matches its marker exactly.

        ``None`` means *path* has no marker (cloud images, workspace disks).
        A marker must name this path, its size and SHA-256, and the image
        (``qemu-img info`` in *info*) must be self-contained. Every mismatch
        raises ``ValueError`` naming it; nothing may build on such an image.
        Blocking: hashes the file unless the digest cache is current, and a
        digest that differs from the marker once more from storage.
        """
        marker = path.with_suffix(".manifest.json")
        if marker.is_symlink():
            raise ValueError("Publication marker is a symlink")
        if not marker.exists():
            return None
        manifest = json.loads(marker.read_text())
        if not is_json_object(manifest):
            raise ValueError("Publication marker is malformed")
        if manifest.get("image_path") != str(path.absolute()):
            raise ValueError("Publication marker names another image")
        if manifest.get("size_bytes") != path.stat().st_size:
            raise ValueError("Publication size differs from its marker")
        if info.get("backing-filename") or info.get("full-backing-filename"):
            raise ValueError("Published image must be self-contained")
        digest = self._confirmed_publication_digest(path, manifest.get("sha256"))
        if manifest.get("sha256") != digest:
            raise ValueError(
                f"Publication sha256 {digest} differs from its marker "
                f"{manifest.get('sha256')}"
            )
        self._keep_verified_digest(str(path.absolute()))
        return manifest

    def _keep_verified_digest(self, key: str) -> None:
        """Spare the runner's next process the hashing of an intact image."""
        with self._publication_hash_lock:
            digest = self._publication_hash_cache.get(key)
            if self._verified_digests is not None and digest is not None:
                self._verified_digests.keep(key, digest)

    def _get_domain(self, instance_id: str) -> libvirt.virDomain:
        """Look up a libvirt domain by instance_id."""
        conn = self._libvirt_conn()
        name = self._domain_name(instance_id)
        try:
            return conn.lookupByName(name)
        except libvirt.libvirtError as exc:
            raise RuntimeError(f"VM '{name}' not found: {exc}") from exc

    def _managed_image_roots(self) -> list[Path]:
        """Return publication and cache roots shared by validation and inventory."""
        cache_dir = getattr(
            getattr(self, "_settings", None),
            "qemu_image_cache_dir",
            self._snapshot_dir.parent / "images",
        )
        return [
            self._snapshot_dir,
            Path(cache_dir),
            self._build_image_dir,
        ]

    def _managed_image_path(self, reference: str) -> Path:
        """Reject traversal and symlink components, including nonexistent targets."""
        roots = self._managed_image_roots()
        path = Path(reference)
        if not path.is_absolute():
            if not re.fullmatch(r"[A-Za-z0-9_-]+", reference):
                raise ValueError("Invalid image ID")
            path = self._snapshot_dir / f"{reference}.qcow2"
        if path.suffix != ".qcow2" or ".." in path.parts:
            raise ValueError("Invalid image path")
        if not any(path.is_relative_to(root.absolute()) for root in roots):
            raise ValueError("Image outside managed storage")
        if any(parent.is_symlink() for parent in [path, *path.parents]):
            raise ValueError("Symlink image path refused")
        return path.absolute()

    async def _image_info(self, path: Path) -> JsonObject:
        returncode, output = await run_tool_status(
            ["qemu-img", "info", "--force-share", "--output=json", str(path)]
        )
        if returncode:
            raise RuntimeError("Image inspection failed")
        info = json.loads(output)
        if not is_json_object(info):
            raise ValueError("Image inspection returned no object")
        return info
