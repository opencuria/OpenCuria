"""Windows base installation and image build preparation."""

from __future__ import annotations

import asyncio
import contextlib
import os
import uuid
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from pathlib import Path

import libvirt
import structlog
from defusedxml.ElementTree import fromstring as parse_xml

from src.runtime.base import COMMAND_OUTPUT_LIMIT, ProgressCallback
from src.runtime.diagnostics import (
    BUILD_SCRIPT_FAILED,
    BUILD_SCRIPT_TIMEOUT,
    WINDOWS_HOST_UNSUPPORTED,
    OperationError,
    OperationRejectedError,
)

from .guest_os import WINDOWS_STATE_DIR, domain_child, guest_for
from .host import (
    LIBVIRT_QEMU_VDAGENT,
    DomainSpec,
    build_domain_xml,
    start_with_fresh_nvram,
    wait_shut_off,
)
from .host_commands import run_tool
from .lifecycle import QemuLifecycle
from .storage import FILE_MODE, storage_mutation
from .windows_media import (
    BASE_DISK_GB,
    VIRTIO_WIN,
    guest_scripts_archive,
    windows_configure_script,
    windows_edition,
)

logger = structlog.get_logger(__name__)


def serial_lines(path: Path, prefix: str) -> list[str]:
    """Return the printable COM1 lines that start with ``prefix``."""
    try:
        text = path.read_bytes().decode("utf-8", errors="replace")
    except FileNotFoundError:
        return []
    lines: list[str] = []
    for raw in text.replace("\r", "\n").split("\n"):
        line = "".join(ch for ch in raw if ch.isprintable()).strip()
        if prefix in line:
            lines.append(line[line.index(prefix) + len(prefix) :] if prefix else line)
    return lines


@dataclass
class _InstallProgress:
    """Relay the installer's serial progress lines and a periodic heartbeat."""

    serial: Path
    callback: ProgressCallback
    started: float
    reported: int = 0
    heartbeat_interval: float = 300
    next_heartbeat: float = field(init=False)

    def __post_init__(self) -> None:
        self.next_heartbeat = self.started + self.heartbeat_interval

    async def report(self) -> None:
        """Send new setup lines, and a heartbeat every few minutes."""
        lines = await asyncio.to_thread(serial_lines, self.serial, "opencuria-setup: ")
        for line in lines[self.reported :]:
            await self.callback(line)
        now = asyncio.get_running_loop().time()
        if now >= self.next_heartbeat:
            minutes = int((now - self.started) // 60)
            await self.callback(f"Windows installation running ({minutes} min)")
            self.next_heartbeat += self.heartbeat_interval
        self.reported = len(lines)


class QemuWindowsInstall(QemuLifecycle):
    """Install and cache Windows bases unattended for image builds."""

    async def _cleanup_build_instance(self, instance_id: str) -> None:
        """Best-effort cleanup for temporary QEMU image build VMs."""
        try:
            await self.remove_workspace(instance_id)
        except Exception:
            logger.warning(
                "qemu_image_build_cleanup_failed",
                instance_id=instance_id,
                exc_info=True,
            )

    @staticmethod
    def _build_instance_id(operation_id: str | None) -> str:
        """Map one durable operation to exactly one disposable build guest."""
        try:
            identity = uuid.UUID(operation_id)
        except (ValueError, TypeError, AttributeError) as exc:
            raise ValueError("Build requires a valid operation UUID") from exc
        return f"image-build-{identity}"

    def _require_windows_host(self) -> None:
        """Refuse Windows guests on hosts without UEFI Secure Boot or a TPM."""
        caps = parse_xml(
            self._libvirt_conn().getDomainCapabilities(None, "x86_64", "q35", "kvm", 0)
        )

        def values(path: str) -> set[str]:
            return {node.text or "" for node in caps.findall(path)}

        if not (
            "efi" in values("./os/enum[@name='firmware']/value")
            and "yes" in values("./os/loader/enum[@name='secure']/value")
            and "emulator" in values("./devices/tpm/enum[@name='backendModel']/value")
        ):
            raise OperationRejectedError(
                WINDOWS_HOST_UNSUPPORTED,
                "Windows guests need OVMF Secure Boot firmware and swtpm on the host",
            )

    async def _ensure_windows_base(
        self,
        base_distro: str,
        *,
        operation_id: str,
        progress_callback: ProgressCallback | None = None,
    ) -> Path:
        """Return the cached installed base of an edition, installing it once."""
        media = self._windows
        edition = windows_edition(base_distro)
        await asyncio.to_thread(self._require_windows_host)
        try:
            iso, iso_sha256 = await asyncio.to_thread(media.resolve_iso)
        except OperationRejectedError:
            # Without installation media, a base built earlier still serves.
            cached = await asyncio.to_thread(media.cached_base, edition)
            if cached is None:
                raise
            return cached
        base = media.base_path(edition, iso_sha256)
        if await asyncio.to_thread(media.base_ready, base):
            return base
        if progress_callback is not None:
            await progress_callback(
                f"Installing the Windows 11 {edition} base system; this takes a while"
            )
        virtio = await asyncio.to_thread(media.ensure_pinned, VIRTIO_WIN)
        instance_id = f"{self._build_instance_id(operation_id)}-base"
        temp, setup_iso = self._windows_install_files(operation_id, base)
        try:
            await asyncio.to_thread(media.build_setup_iso, edition, setup_iso)
            await self._allocate_windows_install(
                instance_id, temp, iso, virtio, setup_iso
            )
            await self._await_windows_install(instance_id, progress_callback)
            await self._cleanup_build_instance(instance_id)
            await asyncio.to_thread(os.replace, temp, base)
            await asyncio.to_thread(
                media.record_base, base, {"edition": edition, "iso_sha256": iso_sha256}
            )
            logger.info("windows_base_installed", edition=edition, path=str(base))
            return base
        finally:
            await self._cleanup_build_instance(instance_id)
            await asyncio.to_thread(temp.unlink, missing_ok=True)
            await asyncio.to_thread(setup_iso.unlink, missing_ok=True)

    async def _configure_windows_build(
        self, instance_id: str, progress_callback: ProgressCallback | None
    ) -> None:
        """Apply the runner's current guest configuration and scripts to a build.

        Published images therefore carry this runner's bootstrap, generalize
        and shell settings, whatever base installation they derive from.
        """
        code, stdout, stderr = await self.exec_with_input(
            instance_id,
            ["bash", "-s"],
            windows_configure_script(),
            max_output=COMMAND_OUTPUT_LIMIT,
        )
        if progress_callback is not None:
            for line in (stdout + stderr).splitlines():
                if line.strip():
                    await progress_callback(line.rstrip())
        if code != 0:
            raise OperationError(
                BUILD_SCRIPT_FAILED, f"Windows guest configuration failed ({code})"
            )
        await self.put_archive(instance_id, WINDOWS_STATE_DIR, guest_scripts_archive())
        # New SSH sessions pick up the changed machine environment (BASH_ENV).
        await self._invalidate_ssh(instance_id)
        await self._wait_for_ssh(instance_id)

    def _windows_install_files(
        self, operation_id: str, base: Path
    ) -> tuple[Path, Path]:
        """Return the operation-owned temporary system disk and setup media."""
        identity = uuid.UUID(operation_id).hex
        instance_id = f"{self._build_instance_id(operation_id)}-base"
        return (
            base.with_name(base.name + f".tmp-{identity}"),
            self._disk_dir / f"{instance_id}-setup.iso",
        )

    @storage_mutation
    async def _allocate_windows_install(
        self, instance_id: str, disk: Path, iso: Path, virtio: Path, setup_iso: Path
    ) -> None:
        """Define a guest that boots the installer onto an empty system disk."""
        guest = guest_for("windows")
        await run_tool(
            ["qemu-img", "create", "-q", "-f", "qcow2", str(disk), f"{BASE_DISK_GB}G"],
            failure="Failed to create the Windows system disk",
        )
        await asyncio.to_thread(disk.chmod, FILE_MODE)
        guest_network = await self._create_workspace_network(instance_id, dhcp=True)
        seed = await self._create_cloud_init_iso(
            instance_id,
            vm_ip=guest_network.address,
            gateway=guest_network.gateway,
            guest=guest,
        )
        root = parse_xml(
            build_domain_xml(
                DomainSpec(
                    name=self._domain_name(instance_id),
                    vcpus=max(self._settings.qemu_build_vcpus, guest.min_vcpus),
                    memory_mb=max(
                        self._settings.qemu_build_memory_mb, guest.min_memory_mb
                    ),
                    disk_path=str(disk),
                    cloud_init_iso=str(seed),
                    network=guest_network,
                    guest=guest,
                    serial_log=str(self._serial_log_path(instance_id)),
                    vdagent=await self._libvirt_at_least(LIBVIRT_QEMU_VDAGENT),
                )
            )
        )
        # Boot the installer once; afterwards the installed disk boots first.
        os_node = domain_child(root, "./os")
        for boot in os_node.findall("./boot"):
            os_node.remove(boot)
        devices = domain_child(root, "./devices")
        system = domain_child(devices, "./disk[@device='disk']")
        ET.SubElement(system, "boot", order="1")
        for target, source, order in (
            ("sdb", iso, "2"),
            ("sdc", virtio, None),
            ("sdd", setup_iso, None),
        ):
            cdrom = ET.SubElement(devices, "disk", type="file", device="cdrom")
            ET.SubElement(cdrom, "driver", name="qemu", type="raw")
            ET.SubElement(cdrom, "source", file=str(source))
            ET.SubElement(cdrom, "target", dev=target, bus="sata")
            ET.SubElement(cdrom, "readonly")
            if order:
                ET.SubElement(cdrom, "boot", order=order)
        xml = ET.tostring(root, encoding="unicode")

        def define_and_start() -> None:
            conn = self._libvirt_conn()
            start_with_fresh_nvram(conn, conn.defineXML(xml))

        self._guest_cache[instance_id] = guest.name
        await asyncio.to_thread(define_and_start)

    async def _await_windows_install(
        self, instance_id: str, progress_callback: ProgressCallback | None
    ) -> None:
        """Pass the installer's boot prompt, then await the unattended poweroff."""
        domain = await asyncio.to_thread(self._get_domain, instance_id)
        loop = asyncio.get_running_loop()
        # UEFI asks to press a key before booting from the installation DVD.
        prompt_deadline = loop.time() + 45
        while loop.time() < prompt_deadline:
            with contextlib.suppress(libvirt.libvirtError):
                await asyncio.to_thread(
                    domain.sendKey, libvirt.VIR_KEYCODE_SET_LINUX, 0, [57], 1, 0
                )
            await asyncio.sleep(1)
        timeout = getattr(self._settings, "qemu_windows_install_timeout", 14400)
        deadline = loop.time() + timeout
        serial = self._serial_log_path(instance_id)
        overdue = OperationError(
            BUILD_SCRIPT_TIMEOUT,
            f"Windows installation exceeded its {timeout:g}s limit",
        )
        progress = (
            _InstallProgress(serial, progress_callback, started=loop.time())
            if progress_callback is not None
            else None
        )
        await wait_shut_off(
            domain,
            deadline,
            overdue,
            interval=10,
            on_poll=progress.report if progress is not None else None,
        )
        log = await asyncio.to_thread(serial_lines, serial, "")
        if not any("OPENCURIA_SETUP_OK" in line for line in log):
            failure = next(
                (line for line in log if "OPENCURIA_SETUP_FAILED" in line),
                "no result reported",
            )
            raise OperationError(
                BUILD_SCRIPT_FAILED,
                f"Windows base installation failed: {failure[-300:]}",
            )
