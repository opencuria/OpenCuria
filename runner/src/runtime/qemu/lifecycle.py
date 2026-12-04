"""Workspace lifecycle: create, start, stop, reconfigure and remove guests."""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import uuid
import xml.etree.ElementTree as ET
from pathlib import Path

import libvirt
import structlog
from defusedxml.ElementTree import fromstring as parse_xml

from src.runtime.base import RuntimeStatus, WorkspaceConfig
from src.runtime.diagnostics import (
    DISK_SHRINK_UNSUPPORTED,
    INVALID_RESOURCES,
    WORKSPACE_EXISTS,
    OperationRejectedError,
)

from .disks import QemuDisks
from .display import QemuDisplay
from .guest_os import GUEST_OS_VALUES, LINUX, GuestOS
from .host import (
    LIBVIRT_QEMU_VDAGENT,
    DomainSpec,
    build_domain_xml,
    start_with_fresh_nvram,
    workspace_status,
)
from .storage import storage_mutation, workspace_mutation

logger = structlog.get_logger(__name__)


class QemuLifecycle(QemuDisplay, QemuDisks):
    """Drive guest power state and resources through libvirt."""

    def _assert_workspace_domain_absent(self, instance_id: str) -> None:
        """Reject fresh allocation if an exact domain already owns this identity."""
        if any(
            domain.name() == self._domain_name(instance_id)
            for domain in self._libvirt_conn().listAllDomains(0)
        ):
            raise OperationRejectedError(
                WORKSPACE_EXISTS, "Workspace domain already exists"
            )

    @staticmethod
    def _validate_workspace_resources(vcpus: int, memory_mb: int, disk_gb: int) -> None:
        """Reject malformed resource values before allocation.

        Host capacity admission belongs to the control plane; the runner only
        rejects values libvirt cannot represent.
        """
        if min(vcpus, memory_mb, disk_gb) <= 0:
            raise OperationRejectedError(
                INVALID_RESOURCES, "QEMU workspace resources must be positive"
            )

    @workspace_mutation
    async def create_workspace(self, config: WorkspaceConfig) -> str:
        """Create one guest without blocking other guests during SSH readiness."""
        instance_id = await self._create_workspace(config)
        await self._wait_for_ssh(instance_id)
        await self._wait_for_cloud_init(instance_id)
        return instance_id

    @storage_mutation
    async def _create_workspace(self, config: WorkspaceConfig) -> str:
        """Create a new QEMU/KVM VM workspace.

        Each workspace gets its own dedicated /30 NAT network so VMs are
        fully isolated from one another at the network level.
        """
        instance_id = config.workspace_id
        await asyncio.to_thread(self._assert_workspace_domain_absent, instance_id)
        qemu_vcpus = (
            self._settings.qemu_vcpus
            if config.qemu_vcpus is None
            else config.qemu_vcpus
        )
        qemu_memory_mb = (
            self._settings.qemu_memory_mb
            if config.qemu_memory_mb is None
            else config.qemu_memory_mb
        )
        qemu_disk_size_gb = (
            self._settings.qemu_disk_size_gb
            if config.qemu_disk_size_gb is None
            else config.qemu_disk_size_gb
        )
        self._validate_workspace_resources(
            qemu_vcpus, qemu_memory_mb, qemu_disk_size_gb
        )

        disk = self._disk_path(instance_id)
        if await asyncio.to_thread(lambda: disk.exists() or disk.is_symlink()):
            raise OperationRejectedError(
                WORKSPACE_EXISTS, f"Workspace disk already exists: {disk}"
            )

        guest = await asyncio.to_thread(
            self._image_guest, Path(config.image or ""), config.guest_os
        )
        # Validate the base and publish its overlay before allocating a network.
        disk = await self._create_overlay_disk(
            instance_id,
            disk_size_gb=qemu_disk_size_gb,
            base_image=config.image,
        )
        await self._define_and_start_guest(
            instance_id,
            guest=guest,
            disk=disk,
            vcpus=qemu_vcpus,
            memory_mb=qemu_memory_mb,
        )

        logger.info(
            "vm_workspace_created",
            instance_id=instance_id,
            network=self._workspace_network_name(instance_id),
            guest_os=guest.name,
            vcpus=qemu_vcpus,
            memory_mb=qemu_memory_mb,
            disk_size_gb=qemu_disk_size_gb,
        )
        return instance_id

    async def _define_and_start_guest(
        self,
        instance_id: str,
        *,
        guest: GuestOS,
        disk: Path,
        vcpus: int,
        memory_mb: int,
        network: bool = True,
        seed_action: str = "boot",
    ) -> None:
        """Allocate network and seed for a published disk, then boot the guest.

        Shared by workspace creation, clones, image builds and capture copies;
        the guest strategy decides firmware, devices, DHCP and seed contents.
        """
        guest_network = None
        if network:
            guest_network = await self._create_workspace_network(
                instance_id, **({"dhcp": True} if guest.dhcp else {})
            )
        cloud_init_iso = await self._create_cloud_init_iso(
            instance_id,
            vm_ip=guest_network.address if guest_network else None,
            gateway=guest_network.gateway if guest_network else None,
            guest=guest,
            action=seed_action,
        )
        domain_xml = build_domain_xml(
            DomainSpec(
                name=self._domain_name(instance_id),
                vcpus=vcpus,
                memory_mb=memory_mb,
                disk_path=str(disk),
                cloud_init_iso=str(cloud_init_iso),
                network=guest_network,
                guest=guest,
                serial_log=(
                    None
                    if guest.name == LINUX
                    else str(self._serial_log_path(instance_id))
                ),
                vdagent=(
                    guest.name != LINUX
                    and await self._libvirt_at_least(LIBVIRT_QEMU_VDAGENT)
                ),
            )
        )

        def _define_and_start() -> None:
            conn = self._libvirt_conn()
            dom = conn.defineXML(domain_xml)
            # A fresh definition never inherits stale firmware variables.
            if guest.name != LINUX:
                start_with_fresh_nvram(conn, dom)
            else:
                dom.create()  # start the VM

        self._guest_cache[instance_id] = guest.name
        await asyncio.to_thread(_define_and_start)

    @workspace_mutation
    async def stop_workspace(self, instance_id: str) -> None:
        """Gracefully shut down the VM (ACPI shutdown)."""
        await self._invalidate_ssh(instance_id)

        domain = await asyncio.to_thread(self._get_domain, instance_id)
        state, _ = await asyncio.to_thread(domain.state)
        if state in (
            libvirt.VIR_DOMAIN_RUNNING,
            libvirt.VIR_DOMAIN_BLOCKED,
            libvirt.VIR_DOMAIN_SHUTDOWN,
        ):
            if state != libvirt.VIR_DOMAIN_SHUTDOWN:
                await asyncio.to_thread(domain.shutdown)
            # Wait for shutdown with timeout
            guest = await self._resolve_guest(instance_id)
            for _ in range(int(guest.shutdown_timeout)):
                await asyncio.sleep(1)
                state, _ = await asyncio.to_thread(domain.state)
                if state == libvirt.VIR_DOMAIN_SHUTOFF:
                    break
            else:
                # Force destroy if graceful shutdown fails
                await asyncio.to_thread(domain.destroy)
        elif state != libvirt.VIR_DOMAIN_SHUTOFF:
            # A paused/pmsuspended guest cannot process an ACPI shutdown.
            await asyncio.to_thread(domain.destroy)
        state, _ = await asyncio.to_thread(domain.state)
        if state != libvirt.VIR_DOMAIN_SHUTOFF:
            raise RuntimeError("Guest shutdown could not be verified")

        logger.info("vm_workspace_stopped", instance_id=instance_id)

    @workspace_mutation
    async def start_workspace(self, instance_id: str) -> None:
        """Start a guest, then wait for its SSH readiness independently."""
        if await self._start_workspace(instance_id):
            await self._wait_for_ssh(instance_id)
        logger.info("vm_workspace_started", instance_id=instance_id)

    @storage_mutation
    async def _start_workspace(self, instance_id: str) -> bool:
        """Activate the domain; return whether it was not already running."""
        domain = await asyncio.to_thread(self._get_domain, instance_id)
        state, _ = await asyncio.to_thread(domain.state)
        if state in (libvirt.VIR_DOMAIN_RUNNING, libvirt.VIR_DOMAIN_BLOCKED):
            return False
        if state not in (
            libvirt.VIR_DOMAIN_PAUSED,
            libvirt.VIR_DOMAIN_PMSUSPENDED,
            libvirt.VIR_DOMAIN_SHUTOFF,
        ):
            raise RuntimeError(f"Guest cannot start from libvirt state {state}")
        # Re-asserted on every start: a firewall reload may have removed it.
        await asyncio.to_thread(self._host_input_guard.apply)
        # An externally stopped guest may leave a silent cached transport.
        await self._invalidate_ssh(instance_id)
        if instance_id not in self._guest_cache:
            name = await asyncio.to_thread(self._guest_name_of, domain)
            if name in GUEST_OS_VALUES:
                self._guest_cache[instance_id] = name
        if state == libvirt.VIR_DOMAIN_PAUSED:
            await asyncio.to_thread(domain.resume)
        elif state == libvirt.VIR_DOMAIN_PMSUSPENDED:
            await asyncio.to_thread(domain.pMWakeup, 0)
        elif state == libvirt.VIR_DOMAIN_SHUTOFF:
            await asyncio.to_thread(domain.create)
        return True

    @workspace_mutation
    async def reconfigure_workspace(
        self,
        instance_id: str,
        *,
        qemu_vcpus: int,
        qemu_memory_mb: int,
        qemu_disk_size_gb: int,
        restart: bool,
    ) -> None:
        """Stop, update and restart one guest while other lifecycles continue."""
        domain = await asyncio.to_thread(self._get_domain, instance_id)
        state, _ = await asyncio.to_thread(domain.state)
        was_active = state != libvirt.VIR_DOMAIN_SHUTOFF
        await self.validate_reconfigure(
            instance_id,
            qemu_vcpus=qemu_vcpus,
            qemu_memory_mb=qemu_memory_mb,
            qemu_disk_size_gb=qemu_disk_size_gb,
        )
        if was_active:
            await self.stop_workspace(instance_id)
        await self._reconfigure_workspace(
            instance_id,
            qemu_vcpus=qemu_vcpus,
            qemu_memory_mb=qemu_memory_mb,
            qemu_disk_size_gb=qemu_disk_size_gb,
        )
        if (restart or was_active) and await self._start_workspace(instance_id):
            await self._wait_for_ssh(instance_id)

    @storage_mutation
    async def validate_reconfigure(
        self,
        instance_id: str,
        *,
        qemu_vcpus: int,
        qemu_memory_mb: int,
        qemu_disk_size_gb: int,
    ) -> None:
        """Reject malformed values and disk shrinking before stopping the guest."""
        self._validate_workspace_resources(
            qemu_vcpus, qemu_memory_mb, qemu_disk_size_gb
        )
        domain = await asyncio.to_thread(self._get_domain, instance_id)
        root = parse_xml(await asyncio.to_thread(domain.XMLDesc, 0))
        source = root.find("./devices/disk[@device='disk']/source")
        if source is None or not source.get("file"):
            raise RuntimeError(f"Could not resolve disk path for VM {instance_id}")
        info = await self._image_info(Path(source.get("file")))
        current_size = int(info.get("virtual-size", 0))
        if current_size <= 0:
            raise RuntimeError("Could not verify existing QEMU virtual disk size")
        if qemu_disk_size_gb * 1024**3 < current_size:
            raise OperationRejectedError(
                DISK_SHRINK_UNSUPPORTED, "Reducing QEMU disk size is not supported"
            )

    @storage_mutation
    async def _reconfigure_workspace(
        self,
        instance_id: str,
        *,
        qemu_vcpus: int,
        qemu_memory_mb: int,
        qemu_disk_size_gb: int,
    ) -> None:
        """Apply resources only after the caller has verified guest shutdown."""
        domain = await asyncio.to_thread(self._get_domain, instance_id)
        state, _ = await asyncio.to_thread(domain.state)
        if state != libvirt.VIR_DOMAIN_SHUTOFF:
            raise RuntimeError("Resource changes require a shut off guest")

        # Read current disk path from domain XML.
        xml = await asyncio.to_thread(domain.XMLDesc, 0)
        root = parse_xml(xml)
        disk_source = root.find("./devices/disk[@device='disk']/source")
        if disk_source is None:
            raise RuntimeError(
                f"Could not locate disk source in VM XML for {instance_id}"
            )
        disk_path = disk_source.get("file")
        if not disk_path:
            raise RuntimeError(f"Could not resolve disk path for VM {instance_id}")

        # Never shrink existing virtual disks to avoid data loss.
        info_proc = await asyncio.create_subprocess_exec(
            "qemu-img",
            "info",
            "--output=json",
            disk_path,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        info_stdout, info_stderr = await info_proc.communicate()
        if info_proc.returncode != 0:
            raise RuntimeError(f"Failed to inspect disk image: {info_stderr.decode()}")

        disk_info = json.loads(info_stdout.decode() or "{}")
        current_virtual_size = int(disk_info.get("virtual-size", 0))
        requested_size_bytes = qemu_disk_size_gb * 1024 * 1024 * 1024
        if requested_size_bytes < current_virtual_size:
            raise RuntimeError("Reducing QEMU disk size is not supported")
        if requested_size_bytes > current_virtual_size:
            resize_proc = await asyncio.create_subprocess_exec(
                "qemu-img",
                "resize",
                disk_path,
                f"{qemu_disk_size_gb}G",
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            _, resize_stderr = await resize_proc.communicate()
            if resize_proc.returncode != 0:
                raise RuntimeError(
                    f"Failed to resize disk image: {resize_stderr.decode()}"
                )

        memory_kib = qemu_memory_mb * 1024
        memory_node = root.find("./memory")
        if memory_node is None:
            memory_node = ET.SubElement(root, "memory")
        memory_node.set("unit", "KiB")
        memory_node.text = str(memory_kib)

        current_memory_node = root.find("./currentMemory")
        if current_memory_node is None:
            current_memory_node = ET.SubElement(root, "currentMemory")
        current_memory_node.set("unit", "KiB")
        current_memory_node.text = str(memory_kib)

        vcpu_node = root.find("./vcpu")
        if vcpu_node is None:
            vcpu_node = ET.SubElement(root, "vcpu")
        vcpu_node.set("placement", "static")
        vcpu_node.text = str(qemu_vcpus)
        # libvirt rejects a topology that no longer matches the vCPU count.
        topology = root.find("./cpu/topology")
        if topology is not None:
            topology.set("sockets", "1")
            topology.set("dies", "1")
            topology.set("threads", "1")
            topology.set("cores", str(qemu_vcpus))

        updated_xml = ET.tostring(root, encoding="unicode")
        await asyncio.to_thread(lambda: self._libvirt_conn().defineXML(updated_xml))

        logger.info(
            "vm_workspace_reconfigured",
            instance_id=instance_id,
            vcpus=qemu_vcpus,
            memory_mb=qemu_memory_mb,
            disk_size_gb=qemu_disk_size_gb,
        )

    @workspace_mutation
    @storage_mutation
    async def remove_workspace(self, instance_id: str) -> None:
        """Destroy and undefine the VM, its network, disk files and host key."""
        await self._assert_workspace_resources_unconsumed(instance_id)

        await self._invalidate_ssh(instance_id)

        try:
            domain = await asyncio.to_thread(self._get_domain, instance_id)
        except RuntimeError:
            # Only exact absence on successful enumeration permits disk cleanup.
            domains = await asyncio.to_thread(
                lambda: self._libvirt_conn().listAllDomains(0)
            )
            if any(d.name() == self._domain_name(instance_id) for d in domains):
                raise
            domain = None
        try:
            if domain is not None:
                # Paused guests are active too. Destroying a transient domain
                # removes its definition, so only undefine persistent guests.
                persistent = await asyncio.to_thread(domain.isPersistent)
                if await asyncio.to_thread(domain.isActive):
                    await asyncio.to_thread(domain.destroy)
                if persistent:
                    await asyncio.to_thread(
                        domain.undefineFlags,
                        libvirt.VIR_DOMAIN_UNDEFINE_NVRAM
                        | libvirt.VIR_DOMAIN_UNDEFINE_MANAGED_SAVE,
                    )
            domains = await asyncio.to_thread(
                lambda: self._libvirt_conn().listAllDomains(0)
            )
            if any(d.name() == self._domain_name(instance_id) for d in domains):
                raise RuntimeError(
                    "Domain removal could not be verified; disks retained"
                )
        except libvirt.libvirtError as exc:
            raise RuntimeError("Domain removal failed; disks retained") from exc

        # ── Tear down the per-workspace network ───────────────────────
        # Must happen *after* the domain is destroyed so libvirt doesn't
        # refuse to remove the network while it still has active interfaces.
        await self._destroy_workspace_network(instance_id)

        # Clean up files only after the final dependency fence.
        await self._assert_workspace_resources_unconsumed(instance_id)

        def unlink_files() -> None:
            for path in self._workspace_owned_paths(instance_id):
                if path.is_dir() and not path.is_symlink():
                    shutil.rmtree(path)
                else:
                    path.unlink(missing_ok=True)
            directory = os.open(self._disk_dir, os.O_DIRECTORY)
            try:
                os.fsync(directory)
            finally:
                os.close(directory)

        await asyncio.to_thread(unlink_files)
        self._host_key_cache.pop(instance_id, None)
        self._guest_cache.pop(instance_id, None)

        logger.info("vm_workspace_removed", instance_id=instance_id)

    @workspace_mutation
    @storage_mutation
    async def workspace_removed(self, instance_id: str) -> bool:
        """Prove exact absence without inferring ownership of orphan resources."""

        def observe() -> bool:
            conn = self._libvirt_conn()
            domains = conn.listAllDomains(0)
            networks = conn.listAllNetworks(0)
            if any(d.name() == self._domain_name(instance_id) for d in domains):
                return False
            if any(
                n.name() == self._workspace_network_name(instance_id) for n in networks
            ):
                return False
            # An unavailable storage root must not be mistaken for empty storage.
            self._disk_dir.stat()
            for path in self._workspace_owned_paths(instance_id):
                try:
                    path.lstat()
                except FileNotFoundError:
                    continue
                return False
            return True

        return await asyncio.to_thread(observe)

    @workspace_mutation
    async def quiesce_interrupted_workspace(self, instance_id: str) -> str:
        """Stop an exact interrupted guest without claiming credential cleanup."""
        if str(uuid.UUID(instance_id)) != instance_id:
            raise ValueError("Recovery requires a canonical workspace UUID")

        def observe() -> tuple[tuple[str, int, int], int] | None:
            domains = [
                domain
                for domain in self._libvirt_conn().listAllDomains(0)
                if domain.name() == self._domain_name(instance_id)
            ]
            if not domains:
                return None
            if len(domains) != 1:
                raise RuntimeError("Interrupted workspace identity is ambiguous")
            domain = domains[0]
            root = parse_xml(domain.XMLDesc(0))
            namespace = "{https://opencuria.dev/libvirt}"
            owner = root.findtext(
                f"./metadata/{namespace}workspace/{namespace}workspace-id"
            )
            source = root.find("./devices/disk[@device='disk']/source")
            disk = self._disk_path(instance_id).absolute()
            if (
                owner != instance_id
                or source is None
                or source.get("file") != str(disk)
                or any(path.is_symlink() for path in (disk, *disk.parents))
            ):
                raise RuntimeError("Interrupted workspace ownership is unverified")
            stat = disk.stat()
            return (
                (domain.UUIDString(), stat.st_dev, stat.st_ino),
                domain.state()[0],
            )

        before = await asyncio.to_thread(observe)
        if before is None:
            if await self.workspace_removed(instance_id):
                return "absent"
            # Allocation can fail after publishing a disk/seed/network but before
            # defining a guest. Complete dependency observation proves that no
            # guest or backing chain can still mutate these preserved resources.
            # This is quiescence, never absence or credential-clean evidence.
            await self._assert_workspace_resources_unconsumed(instance_id)
            if await asyncio.to_thread(observe) is not None:
                raise RuntimeError("Interrupted workspace appeared during inspection")
            return "partial"
        await self.stop_workspace(instance_id)
        after = await asyncio.to_thread(observe)
        if (
            after is None
            or after[0] != before[0]
            or after[1] != libvirt.VIR_DOMAIN_SHUTOFF
        ):
            raise RuntimeError("Interrupted workspace shutdown could not be verified")
        return "stopped"

    async def workspace_exists(self, instance_id: str) -> bool:
        """Check if a VM domain exists."""
        try:
            await asyncio.to_thread(self._get_domain, instance_id)
            return True
        except RuntimeError as exc:
            cause = exc.__cause__
            if (
                isinstance(cause, libvirt.libvirtError)
                and cause.get_error_code() == libvirt.VIR_ERR_NO_DOMAIN
            ):
                return False
            raise

    async def get_workspace_status(self, instance_id: str) -> RuntimeStatus:
        """Map libvirt domain state to a RuntimeStatus."""
        domain_name = self._domain_name(instance_id)
        try:
            domain = await asyncio.to_thread(self._get_domain, instance_id)
            state, _ = await asyncio.to_thread(domain.state)
        except RuntimeError as exc:
            cause = exc.__cause__
            if (
                not isinstance(cause, libvirt.libvirtError)
                or cause.get_error_code() != libvirt.VIR_ERR_NO_DOMAIN
            ):
                raise
            return RuntimeStatus(
                instance_id=instance_id, status="removed", name=domain_name
            )

        return RuntimeStatus(
            instance_id=instance_id,
            status=workspace_status(state),
            name=domain_name,
        )
