"""Image builds: build guests, generalization and publication."""

from __future__ import annotations

import asyncio
import contextlib
import io
import tarfile
import uuid
from datetime import datetime, timezone
from functools import cached_property
from pathlib import Path

import asyncssh
import libvirt
import structlog

from src.runtime.base import ImageBuild, ProgressCallback
from src.runtime.diagnostics import (
    BUILD_QUEUE_TIMEOUT,
    BUILD_SCRIPT_FAILED,
    BUILD_SCRIPT_TIMEOUT,
    GENERALIZE_FAILED,
    OperationError,
    OperationRejectedError,
)
from src.runtime.guest_paths import GUEST_TMP
from src.runtime.json_values import JsonObject

from .guest_os import LINUX, GuestOS, guest_for_distro
from .lifecycle import GuestLaunch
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
        progress_callback: ProgressCallback | None,
    ) -> None:
        """Run an SSH command and stream combined output line-by-line."""
        ssh = await self._get_ssh(instance_id)
        process = await ssh.create_process(
            await self._guest_command(instance_id, command),
            stdin=asyncssh.DEVNULL,
            stderr=asyncssh.STDOUT,
        )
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
        self, instance_id: str, base_image: Path, guest: GuestOS
    ) -> Path:
        """Allocate subnet, disk and domain atomically against storage scans."""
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
            instance_id, GuestLaunch(guest, disk, vcpus=vcpus, memory_mb=memory_mb)
        )
        return disk

    @workspace_mutation
    async def _finalize_build_image(
        self,
        instance_id: str,
        disk: Path,
        target: Path,
        manifest: JsonObject,
        guest: GuestOS,
    ) -> JsonObject:
        """Stop (and generalize) before taking the graph lock for publication."""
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

    @cached_property
    def _build_semaphore(self) -> asyncio.Semaphore:
        """Build slots of this runner (``qemu_build_concurrency``)."""
        return asyncio.Semaphore(getattr(self._settings, "qemu_build_concurrency", 2))

    @cached_property
    def _base_image_locks(self) -> dict[str, asyncio.Lock]:
        """Serialize base image cache publication per distro (and Windows)."""
        return {}

    async def build_image(
        self, build: ImageBuild, progress_callback: ProgressCallback | None = None
    ) -> dict[str, str | int]:
        """Queue builds for a configured build slot before issuing physical effects."""
        self._build_instance_id(build.operation_id)
        if not build.image_instance_id:
            raise RuntimeError("Build requires operation and image identity")
        self._managed_image_path(build.image_path)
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
            return await self._build_image(build, progress_callback)
        finally:
            self._build_semaphore.release()

    async def _build_base_image(
        self,
        build: ImageBuild,
        guest: GuestOS,
        progress_callback: ProgressCallback | None,
    ) -> Path:
        """Return the base image, downloading or installing it once per distro.

        Downloads and qemu-img validation must not block heartbeat delivery.
        Cache publication is serialized per distro, not guest provisioning;
        Windows installs one base at a time (it is long and shares the ISO).
        """
        distro, separator, version = build.base_distro.strip().lower().partition(":")
        cache_key = f"{distro.strip()}:{version.strip()}" if separator else distro
        if guest.name != LINUX:
            cache_key = "windows"
        async with self._base_image_locks.setdefault(cache_key, asyncio.Lock()):
            if guest.name == LINUX:
                return await asyncio.to_thread(
                    self._resolve_build_base_image, build.base_distro
                )
            return await self._ensure_windows_base(
                build.base_distro,
                operation_id=str(build.operation_id),
                progress_callback=progress_callback,
            )

    async def _run_build_script(
        self,
        instance_id: str,
        guest: GuestOS,
        init_script: str,
        progress_callback: ProgressCallback | None,
    ) -> None:
        """Upload the build script and run it within the configured limit."""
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

        async def provision() -> None:
            await self.put_archive(instance_id, GUEST_TMP, archive.getvalue())
            await self._stream_ssh_process(
                instance_id, build.command, progress_callback
            )

        timeout = getattr(self._settings, "qemu_build_script_timeout", 7200)
        try:
            await asyncio.wait_for(provision(), timeout=timeout)
        except asyncio.TimeoutError as exc:
            raise OperationError(
                BUILD_SCRIPT_TIMEOUT,
                f"Image build script exceeded its {timeout:g}s execution limit",
            ) from exc

    @drain_cancellation
    async def _build_image(
        self, build: ImageBuild, progress_callback: ProgressCallback | None
    ) -> dict[str, str | int]:
        """Provision and publish a temporary guest in an acquired build slot."""
        target_path = self._managed_image_path(build.image_path)
        if not build.operation_id or not build.image_instance_id:
            raise RuntimeError("Build requires operation and image identity")
        guest = guest_for_distro(build.base_distro)
        base_image = await self._build_base_image(build, guest, progress_callback)
        instance_id = self._build_instance_id(build.operation_id)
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
            disk = await self._prepare_build_instance(instance_id, base_image, guest)
            await self._wait_for_ssh(instance_id)
            await self._wait_for_cloud_init(instance_id)
            if progress_callback is not None:
                await progress_callback("Temporary build VM is ready")
            if guest.name != LINUX:
                await self._configure_windows_build(instance_id, progress_callback)
            await self._run_build_script(
                instance_id, guest, build.init_script, progress_callback
            )
            manifest = await self._finalize_build_image(
                instance_id,
                disk,
                target_path,
                {
                    "kind": "build",
                    "operation_id": build.operation_id,
                    "image_instance_id": build.image_instance_id,
                    "created_at": datetime.now(timezone.utc).isoformat(),
                },
                guest,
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
