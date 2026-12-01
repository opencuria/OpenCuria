"""Image builds: build guests, generalization and publication."""

from __future__ import annotations

import asyncio
import contextlib
import io
import tarfile
import uuid
from datetime import datetime, timezone
from pathlib import Path

import asyncssh
import libvirt
import structlog

from src.runtime.diagnostics import (
    BUILD_QUEUE_TIMEOUT,
    BUILD_SCRIPT_FAILED,
    BUILD_SCRIPT_TIMEOUT,
    GENERALIZE_FAILED,
    OperationError,
    OperationRejectedError,
)

from .guest_os import LINUX, GuestOS, guest_for, guest_for_distro
from .publication import QemuPublication
from .storage import drain_cancellation, storage_mutation, workspace_mutation
from .windows_install import QemuWindowsInstall

logger = structlog.get_logger(__name__)


class QemuImageBuilds(QemuWindowsInstall, QemuPublication):
    """Run image definitions in disposable guests and publish the result."""

    async def _stream_ssh_process(
        self,
        instance_id: str,
        command: str,
        progress_callback,
    ) -> None:
        """Run an SSH command and stream combined output line-by-line."""
        ssh = await self._get_ssh(instance_id)
        process = await ssh.create_process(
            await self._guest_command(instance_id, command),
            stdin=asyncssh.DEVNULL,
            stderr=asyncssh.STDOUT,
        )
        assert process.stdout is not None
        async for line in process.stdout:
            if progress_callback is not None:
                await progress_callback(line.rstrip("\n"))
        await process.wait_closed()
        exit_code = self._require_exit_status(process)
        if exit_code != 0:
            raise OperationError(
                BUILD_SCRIPT_FAILED,
                f"QEMU image build failed with exit code {exit_code}",
            )

    async def _cleanup_build_instance(self, instance_id: str) -> None:
        """Best-effort cleanup for temporary QEMU image build VMs."""
        try:
            await self.remove_workspace(instance_id)
        except Exception:
            logger.warning("qemu_image_build_cleanup_failed", instance_id=instance_id)

    @staticmethod
    def _build_instance_id(operation_id: str) -> str:
        """Map one durable operation to exactly one disposable build guest."""
        try:
            identity = uuid.UUID(operation_id)
        except (ValueError, TypeError, AttributeError) as exc:
            raise ValueError("Build requires a valid operation UUID") from exc
        return f"image-build-{identity}"

    async def recover_interrupted_build(self, operation_id: str) -> None:
        """Remove only the interrupted operation's exact temporary guest."""
        instance_id = self._build_instance_id(operation_id)
        for guest_id in (instance_id, f"{instance_id}-base"):
            await self.remove_workspace(guest_id)
            if not await self.workspace_removed(guest_id):
                raise RuntimeError("Interrupted image build resources remain present")
        identity = uuid.UUID(operation_id).hex

        def remove_install_files() -> None:
            (self._disk_dir / f"{instance_id}-base-setup.iso").unlink(missing_ok=True)
            cache = self._windows.cache_dir
            if cache.is_dir():
                for path in cache.glob(f"windows-11-*.qcow2.tmp-{identity}"):
                    path.unlink(missing_ok=True)

        await asyncio.to_thread(remove_install_files)

    @storage_mutation
    async def _prepare_build_instance(
        self, instance_id: str, base_image: Path, guest: GuestOS | None = None
    ) -> Path:
        """Allocate subnet, disk and domain atomically against storage scans."""
        guest = guest or guest_for(LINUX)
        disk_size_gb = self._settings.qemu_disk_size_gb
        vcpus = getattr(self._settings, "qemu_build_vcpus", self._settings.qemu_vcpus)
        memory_mb = getattr(
            self._settings, "qemu_build_memory_mb", self._settings.qemu_memory_mb
        )
        if guest.name != LINUX:
            info = await self._image_info(base_image)
            base_gib = (int(info["virtual-size"]) + 1024**3 - 1) // 1024**3
            disk_size_gb = max(disk_size_gb, base_gib, guest.min_disk_gb)
            vcpus = max(vcpus, guest.min_vcpus)
            memory_mb = max(memory_mb, guest.min_memory_mb)
        disk = await self._create_overlay_disk(
            instance_id,
            disk_size_gb=disk_size_gb,
            base_image=str(base_image),
        )
        await self._define_and_start_guest(
            instance_id, guest=guest, disk=disk, vcpus=vcpus, memory_mb=memory_mb
        )
        return disk

    @workspace_mutation
    async def _finalize_build_image(
        self,
        instance_id: str,
        disk: Path,
        target: Path,
        manifest: dict,
        guest: GuestOS | None = None,
    ) -> dict:
        """Stop (and generalize) before taking the graph lock for publication."""
        guest = guest or guest_for(LINUX)
        await self.stop_workspace(instance_id)
        if guest.generalize_on_publish:
            await self._generalize_stopped_guest(instance_id)
        if guest.name != LINUX:
            manifest = {**manifest, "guest_os": guest.name}
        return await self._publish_image(disk, target, manifest)

    async def _generalize_stopped_guest(self, instance_id: str) -> None:
        """Boot a stopped guest once with a ``generalize`` seed and await poweroff.

        The guest removes its per-instance state, generalizes and powers off;
        its COM1 log carries the verdict. Only disposable guests are
        generalized: build guests in place, capture copies on their overlay.
        """
        guest = await self._resolve_guest(instance_id)
        await self._create_cloud_init_iso(instance_id, guest=guest, action="generalize")
        await asyncio.to_thread(
            self._serial_log_path(instance_id).unlink, missing_ok=True
        )
        domain = await asyncio.to_thread(self._get_domain, instance_id)
        await asyncio.to_thread(domain.create)
        await self._await_generalized(instance_id)

    async def _await_generalized(self, instance_id: str) -> None:
        """Wait for a generalizing guest to power off and verify its result."""
        timeout = getattr(self._settings, "qemu_generalize_timeout", 3600)
        domain = await asyncio.to_thread(self._get_domain, instance_id)
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout
        while (await asyncio.to_thread(domain.state))[0] != libvirt.VIR_DOMAIN_SHUTOFF:
            if loop.time() > deadline:
                with contextlib.suppress(libvirt.libvirtError):
                    await asyncio.to_thread(domain.destroy)
                raise OperationError(
                    GENERALIZE_FAILED,
                    f"Guest did not finish generalizing within {timeout:g}s",
                )
            await asyncio.sleep(5)

        def verdict() -> str:
            try:
                text = self._serial_log_path(instance_id).read_text(errors="replace")
            except FileNotFoundError:
                return ""
            return text

        log = await asyncio.to_thread(verdict)
        if "OPENCURIA_GENERALIZE_OK" in log:
            logger.info("vm_guest_generalized", instance_id=instance_id)
            return
        reason = "no result reported"
        for line in log.splitlines():
            if "OPENCURIA_GENERALIZE_FAILED" in line:
                reason = line.split("OPENCURIA_GENERALIZE_FAILED", 1)[1].strip()[:300]
        logger.warning(
            "vm_guest_generalize_failed", instance_id=instance_id, reason=reason
        )
        raise OperationError(
            GENERALIZE_FAILED, f"Guest generalization failed: {reason}"
        )

    async def build_image(
        self,
        *,
        base_distro: str,
        init_script: str,
        image_path: str,
        operation_id: str | None = None,
        image_instance_id: str | None = None,
        progress_callback=None,
    ) -> dict[str, str | int]:
        """Queue builds for a configured build slot before issuing physical effects."""
        self._build_instance_id(operation_id)
        if not image_instance_id:
            raise RuntimeError("Build requires operation and image identity")
        self._managed_image_path(image_path)
        if not hasattr(self, "_build_semaphore"):
            self._build_semaphore = asyncio.Semaphore(
                getattr(self._settings, "qemu_build_concurrency", 2)
            )
        timeout = getattr(self._settings, "qemu_build_queue_timeout", 1800)
        if self._build_semaphore.locked() and progress_callback is not None:
            await progress_callback("Waiting for an image build slot")
        try:
            await asyncio.wait_for(self._build_semaphore.acquire(), timeout=timeout)
        except asyncio.TimeoutError as exc:
            raise OperationRejectedError(
                BUILD_QUEUE_TIMEOUT, "Image build queue timed out waiting for a slot"
            ) from exc
        try:
            return await self._build_image(
                base_distro=base_distro,
                init_script=init_script,
                image_path=image_path,
                operation_id=operation_id,
                image_instance_id=image_instance_id,
                progress_callback=progress_callback,
            )
        finally:
            self._build_semaphore.release()

    @drain_cancellation
    async def _build_image(
        self,
        *,
        base_distro: str,
        init_script: str,
        image_path: str,
        operation_id: str | None,
        image_instance_id: str | None,
        progress_callback,
    ) -> dict[str, str | int]:
        """Provision and publish a temporary guest in an acquired build slot."""
        target_path = self._managed_image_path(image_path)
        if not operation_id or not image_instance_id:
            raise RuntimeError("Build requires operation and image identity")
        # Downloads and qemu-img validation must not block heartbeat delivery.
        # Serialize cache publication per distro, not the guest provisioning.
        if not hasattr(self, "_base_image_locks"):
            self._base_image_locks: dict[str, asyncio.Lock] = {}
        distro, separator, version = base_distro.strip().lower().partition(":")
        cache_key = f"{distro.strip()}:{version.strip()}" if separator else distro
        cache_lock = self._base_image_locks.setdefault(cache_key, asyncio.Lock())
        guest = guest_for_distro(base_distro)
        if guest.name != LINUX:
            # One installation at a time: it is long and shares the ISO.
            cache_lock = self._base_image_locks.setdefault("windows", asyncio.Lock())
        async with cache_lock:
            if guest.name == LINUX:
                base_image = await asyncio.to_thread(
                    self._resolve_build_base_image, base_distro
                )
            else:
                base_image = await self._ensure_windows_base(
                    base_distro,
                    operation_id=operation_id,
                    progress_callback=progress_callback,
                )
        instance_id = self._build_instance_id(operation_id)
        await asyncio.to_thread(
            self._ensure_host_directory,
            target_path.parent,
            writable_hint=(
                f"sudo install -d -o $USER -g $USER -m 711 '{target_path.parent}'"
            ),
        )

        if progress_callback is not None:
            await progress_callback(f"Using base image {base_image.name}")

        try:
            if guest.name == LINUX:
                disk = await self._prepare_build_instance(instance_id, base_image)
            else:
                disk = await self._prepare_build_instance(
                    instance_id, base_image, guest
                )
            await self._wait_for_ssh(instance_id)
            await self._wait_for_cloud_init(instance_id)

            if progress_callback is not None:
                await progress_callback("Temporary build VM is ready")
            if guest.name != LINUX:
                await self._configure_windows_build(instance_id, progress_callback)

            build = guest.build_script()
            script_body = init_script.strip() or (
                "#!/bin/bash\nset -euo pipefail\n"
                if guest.name == LINUX
                else "$ErrorActionPreference = 'Stop'\n"
            )
            archive = io.BytesIO()
            script_bytes = script_body.encode("utf-8")
            with tarfile.open(fileobj=archive, mode="w") as tar:
                info = tarfile.TarInfo(name=build.filename)
                info.mode = 0o700
                info.size = len(script_bytes)
                tar.addfile(info, io.BytesIO(script_bytes))
            archive.seek(0)

            async def provision() -> None:
                await self.put_archive(instance_id, "/tmp", archive.getvalue())
                await self._stream_ssh_process(
                    instance_id,
                    build.command,
                    progress_callback,
                )

            timeout = getattr(self._settings, "qemu_build_script_timeout", 7200)
            try:
                await asyncio.wait_for(provision(), timeout=timeout)
            except asyncio.TimeoutError as exc:
                raise OperationError(
                    BUILD_SCRIPT_TIMEOUT,
                    f"Image build script exceeded its {timeout:g}s execution limit",
                ) from exc

            manifest = await self._finalize_build_image(
                instance_id,
                disk,
                target_path,
                {
                    "kind": "build",
                    "operation_id": operation_id,
                    "image_instance_id": image_instance_id,
                    "created_at": datetime.now(timezone.utc).isoformat(),
                },
                **({} if guest.name == LINUX else {"guest": guest}),
            )

            if progress_callback is not None:
                await progress_callback(f"QEMU image finalized at {target_path}")

            return {
                "image_path": str(target_path),
                "size_bytes": str(manifest["size_bytes"]),
                "min_disk_size_gb": manifest["min_disk_size_gb"],
                "virtual_size_bytes": manifest["virtual_size_bytes"],
            }
        finally:
            await self._cleanup_build_instance(instance_id)
