"""Workspace image instances: capture, delete and clone workspaces."""

from __future__ import annotations

import asyncio
import json
import os
import uuid
from datetime import datetime, timezone
from pathlib import Path

import libvirt
import structlog

from ..base import ImageInstanceInfo
from ..diagnostics import IMAGE_INVALID, IMAGE_UNAVAILABLE, OperationRejectedError
from .builds import QemuImageBuilds
from .guest_os import LINUX, GuestOS
from .storage import storage_mutation, workspace_mutation

logger = structlog.get_logger(__name__)


class QemuImageInstances(QemuImageBuilds):
    """Capture workspaces as images and create workspaces from them."""

    @workspace_mutation
    async def create_image_instance(
        self,
        instance_id: str,
        name: str,
        *,
        image_instance_id: str | None = None,
        operation_id: str | None = None,
        credential_clean: bool = False,
    ) -> ImageInstanceInfo:
        """Capture only a proven scrubbed, fully shut off guest; no live freeze.

        Guests that must be generalized (Windows) are never modified: a
        disposable copy on an overlay of the stopped disk is generalized and
        published instead, so the source keeps its identity and license.
        """
        if not credential_clean or not image_instance_id or not operation_id:
            raise RuntimeError(
                "Capture requires deterministic identity and scrub proof"
            )
        image_instance_id = str(uuid.UUID(image_instance_id))
        target = self._managed_image_path(image_instance_id)
        guest = await self._resolve_guest(instance_id)
        manifest_fields = {
            "operation_id": operation_id,
            "image_instance_id": image_instance_id,
            "instance_id": instance_id,
            "name": name,
            "created_at": datetime.now(timezone.utc).isoformat(),
            "credential_clean": True,
            "kind": "capture",
        }
        if guest.name != LINUX:
            manifest_fields["guest_os"] = guest.name
        if not guest.generalize_on_publish:
            manifest = await self._publish_capture(
                instance_id, self._disk_path(instance_id), target, manifest_fields
            )
        else:
            copy_id = self._capture_copy_id(operation_id)
            try:
                copy_disk = await self._prepare_capture_copy(
                    instance_id, copy_id, guest
                )
                await self._await_generalized(copy_id)
                manifest = await self._publish_capture(
                    instance_id, copy_disk, target, manifest_fields
                )
            finally:
                await self._cleanup_build_instance(copy_id)
        return ImageInstanceInfo(
            image_instance_id,
            instance_id,
            name,
            datetime.fromisoformat(manifest["created_at"]),
            manifest["size_bytes"],
            min_disk_size_gb=manifest["min_disk_size_gb"],
            virtual_size_bytes=manifest["virtual_size_bytes"],
        )

    @staticmethod
    def _capture_copy_id(operation_id: str) -> str:
        """Map one capture operation to exactly one disposable generalize guest."""
        try:
            identity = uuid.UUID(operation_id)
        except (ValueError, TypeError, AttributeError) as exc:
            raise ValueError("Capture requires a valid operation UUID") from exc
        return f"image-capture-{identity}"

    async def _require_shut_off(self, instance_id: str) -> None:
        domain = await asyncio.to_thread(self._get_domain, instance_id)
        state, _ = await asyncio.to_thread(domain.state)
        if state != libvirt.VIR_DOMAIN_SHUTOFF:
            raise RuntimeError("Capture requires shut off guest")

    @storage_mutation
    async def _publish_capture(
        self, instance_id: str, disk: Path, target: Path, manifest: dict
    ) -> dict:
        """Publish a capture while the source guest is proven shut off."""
        await self._require_shut_off(instance_id)
        return await self._publish_image(disk, target, manifest)

    @storage_mutation
    async def _prepare_capture_copy(
        self, instance_id: str, copy_id: str, guest: GuestOS
    ) -> Path:
        """Boot a network-less copy of the stopped source that generalizes itself.

        The overlay only reads the source disk; the inventory fence keeps the
        source from being removed while the copy exists.
        """
        await self._require_shut_off(instance_id)
        source = self._disk_path(instance_id)
        info = await self._image_info(source)
        size_gb = (int(info["virtual-size"]) + 1024**3 - 1) // 1024**3
        copy_disk = await self._create_overlay_disk(
            copy_id, disk_size_gb=size_gb, base_image=str(source)
        )
        await self._define_and_start_guest(
            copy_id,
            guest=guest,
            disk=copy_disk,
            vcpus=max(self._settings.qemu_build_vcpus, guest.min_vcpus),
            memory_mb=max(self._settings.qemu_build_memory_mb, guest.min_memory_mb),
            network=False,
            seed_action="generalize",
        )
        return copy_disk

    async def recover_interrupted_capture(self, operation_id: str) -> None:
        """Remove only the interrupted capture's exact generalize copy."""
        copy_id = self._capture_copy_id(operation_id)
        await self.remove_workspace(copy_id)
        if not await self.workspace_removed(copy_id):
            raise RuntimeError("Interrupted capture resources remain present")

    @storage_mutation
    async def delete_image_instance(self, image_ref: str) -> None:
        """Full graph rescan; unknown inspection never proves zero dependencies."""
        target = await asyncio.to_thread(self._managed_image_path, image_ref)
        scan = await self.inventory()
        if not scan.complete:
            raise RuntimeError("Incomplete inventory blocks deletion")
        key = str(target)
        if any(key in item.dependencies for item in scan.resources):
            raise RuntimeError(
                "Image has physical dependents: "
                + ", ".join(
                    r.resource_id for r in scan.resources if key in r.dependencies
                )
            )
        resource = next((r for r in scan.resources if r.resource_id == key), None)
        if resource and resource.state != "ready":
            raise RuntimeError("Unknown image cannot be deleted")

        def unlink_publication() -> None:
            marker = target.with_suffix(".manifest.json")
            changed = False
            for path in (target, marker):
                try:
                    path.unlink()
                    changed = True
                except FileNotFoundError:
                    pass
            for path in (target, marker):
                try:
                    path.lstat()
                except FileNotFoundError:
                    continue
                raise RuntimeError("Image deletion incomplete")
            try:
                directory = os.open(target.parent, os.O_DIRECTORY)
            except FileNotFoundError:
                if changed:
                    raise
                return
            try:
                os.fsync(directory)
            finally:
                os.close(directory)

        await asyncio.to_thread(unlink_publication)

    @workspace_mutation
    async def create_workspace_from_image_instance(
        self,
        image_ref: str,
        new_instance_id: str,
        *,
        qemu_vcpus: int | None = None,
        qemu_memory_mb: int | None = None,
        qemu_disk_size_gb: int | None = None,
        guest_os: str | None = None,
    ) -> str:
        """Clone one guest, keeping readiness outside the storage graph lock."""
        instance_id = await self._create_workspace_from_image_instance(
            image_ref,
            new_instance_id,
            qemu_vcpus=qemu_vcpus,
            qemu_memory_mb=qemu_memory_mb,
            qemu_disk_size_gb=qemu_disk_size_gb,
            guest_os=guest_os,
        )
        await self._wait_for_ssh(instance_id)
        await self._wait_for_cloud_init(instance_id)
        return instance_id

    @storage_mutation
    async def _create_workspace_from_image_instance(
        self,
        image_ref: str,
        new_instance_id: str,
        *,
        qemu_vcpus: int | None = None,
        qemu_memory_mb: int | None = None,
        qemu_disk_size_gb: int | None = None,
        guest_os: str | None = None,
    ) -> str:
        """Create a workspace from an image instance.

        Creates a new QCOW2 overlay backed by the published image
        and starts a new VM.
        """
        await asyncio.to_thread(self._assert_workspace_domain_absent, new_instance_id)
        qemu_vcpus = self._settings.qemu_vcpus if qemu_vcpus is None else qemu_vcpus
        qemu_memory_mb = (
            self._settings.qemu_memory_mb if qemu_memory_mb is None else qemu_memory_mb
        )
        qemu_disk_size_gb = (
            self._settings.qemu_disk_size_gb
            if qemu_disk_size_gb is None
            else qemu_disk_size_gb
        )
        self._validate_workspace_resources(
            qemu_vcpus, qemu_memory_mb, qemu_disk_size_gb
        )
        snapshot_path = self._managed_image_path(image_ref)
        if not snapshot_path.exists():
            raise OperationRejectedError(
                IMAGE_UNAVAILABLE, f"Image {image_ref} not found"
            )

        if not snapshot_path.with_suffix(".manifest.json").exists():
            raise OperationRejectedError(
                IMAGE_INVALID, "Clone requires a published image manifest"
            )

        def validate_publication() -> None:
            manifest = json.loads(
                snapshot_path.with_suffix(".manifest.json").read_text()
            )
            if (
                manifest.get("image_path") != str(snapshot_path)
                or manifest.get("size_bytes") != snapshot_path.stat().st_size
                or manifest.get("sha256") != self._publication_digest(snapshot_path)
            ):
                raise OperationRejectedError(
                    IMAGE_INVALID, "Invalid published image manifest"
                )

        await asyncio.to_thread(validate_publication)
        info = await self._image_info(snapshot_path)
        if info.get("backing-filename") or info.get("full-backing-filename"):
            raise OperationRejectedError(
                IMAGE_INVALID, "Published image must be self-contained"
            )
        guest = await asyncio.to_thread(self._image_guest, snapshot_path, guest_os)
        # Use the same exclusive sparse overlay publication as fresh guests.
        # Too-small requests fail before allocating a disk or network.
        new_disk = await self._create_overlay_disk(
            new_instance_id,
            disk_size_gb=qemu_disk_size_gb,
            base_image=str(snapshot_path),
        )
        # Dedicated isolated network, fresh seed identity, guest-specific domain.
        await self._define_and_start_guest(
            new_instance_id,
            guest=guest,
            disk=new_disk,
            vcpus=qemu_vcpus,
            memory_mb=qemu_memory_mb,
        )

        logger.info(
            "vm_workspace_cloned",
            snapshot_id=image_ref,
            new_instance_id=new_instance_id,
        )
        return new_instance_id
