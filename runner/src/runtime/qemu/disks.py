"""Workspace disks: QCOW2 overlays, cloud base images and seed media."""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import re
import shutil
import uuid
from pathlib import Path

import structlog
from typing_extensions import override

from src.runtime.diagnostics import (
    DISK_BELOW_IMAGE_MINIMUM,
    IMAGE_INVALID,
    IMAGE_UNAVAILABLE,
    WORKSPACE_EXISTS,
    OperationRejectedError,
)

from .downloads import download
from .guest_os import LINUX, GuestOS, SeedSpec, guest_for
from .host import QemuHost
from .host_commands import host_program, run_host_program, run_tool
from .storage import FILE_MODE, IMAGE_FILE_MODE

logger = structlog.get_logger(__name__)

#: Programs that write a cloud-init seed ISO, in order of preference.
_ISO_TOOLS = ("genisoimage", "mkisofs")


def _iso_tool() -> str:
    """Return the absolute path of the first installed seed ISO writer."""
    for tool in _ISO_TOOLS:
        with contextlib.suppress(FileNotFoundError):
            return host_program(tool)
    raise RuntimeError(
        "Neither genisoimage nor mkisofs found — install one to create cloud-init ISOs"
    )


class QemuDisks(QemuHost):
    """Create overlay disks, fetch base images and write seed ISOs."""

    async def _create_overlay_disk(
        self,
        instance_id: str,
        *,
        disk_size_gb: int,
        base_image: str | None = None,
    ) -> Path:
        """Create a QCOW2 overlay backed by the base image.

        Every refusal precedes the first write, so callers may rely on
        ``OperationRejectedError`` meaning that no disk was allocated.
        """
        disk = self._disk_path(instance_id)
        if not base_image:
            raise OperationRejectedError(
                IMAGE_UNAVAILABLE,
                "QEMU overlay creation requires an explicit base image",
            )
        disk_present = await asyncio.to_thread(
            lambda: disk.exists() or disk.is_symlink()
        )
        if disk_present:
            raise OperationRejectedError(
                WORKSPACE_EXISTS, f"Workspace disk already exists: {disk}"
            )
        backing_path = await asyncio.to_thread(Path(base_image).absolute)
        backing = str(backing_path)
        if not await asyncio.to_thread(backing_path.exists):
            raise OperationRejectedError(
                IMAGE_UNAVAILABLE, f"QEMU base image not found: {backing}"
            )

        info = await self._image_info(Path(backing))
        if info.get("format") != "qcow2":
            raise OperationRejectedError(IMAGE_INVALID, "QEMU base image must be QCOW2")
        try:
            # A publication must still match its marker before anything builds
            # on it; unpublished bases (cloud images, source disks) have none.
            await asyncio.to_thread(self._verify_publication, Path(backing), info)
        except (OSError, ValueError) as exc:
            raise OperationRejectedError(
                IMAGE_INVALID, f"Invalid published image manifest: {exc}"
            ) from exc
        disk_size_bytes = disk_size_gb * 1024**3
        if disk_size_bytes < int(info["virtual-size"]):
            minimum = (int(info["virtual-size"]) + 1024**3 - 1) // 1024**3
            raise OperationRejectedError(
                DISK_BELOW_IMAGE_MINIMUM,
                f"Requested QEMU disk size is smaller than image minimum {minimum} GiB",
            )
        temp = disk.with_name(disk.name + ".tmp-" + uuid.uuid4().hex)
        await run_tool(
            [
                "qemu-img",
                "create",
                "-f",
                "qcow2",
                "-F",
                "qcow2",
                "-b",
                backing,
                str(temp),
                str(disk_size_bytes),
            ],
            failure="Failed to create overlay disk",
        )

        def commit_overlay() -> None:
            # Exclusive publication also protects against another runner process
            # or an operator creating the final path after our initial check.
            temp.chmod(FILE_MODE)
            with temp.open("rb") as stream:
                os.fsync(stream.fileno())
            os.link(temp, disk)
            temp.unlink()
            directory = os.open(disk.parent, os.O_DIRECTORY)
            try:
                os.fsync(directory)
            finally:
                os.close(directory)

        await asyncio.to_thread(commit_overlay)
        return disk

    def _resolve_build_base_image(self, base_distro: str) -> Path:
        """Resolve or download the QEMU base image for a distro string."""
        distro = (base_distro or "").strip().lower()
        if distro.startswith("ubuntu:"):
            return self._ensure_ubuntu_cloud_image(distro.split(":", 1)[1].strip())

        raise RuntimeError(
            "Unsupported QEMU base distro "
            f"'{base_distro or 'unknown'}'. Use ubuntu:<version>."
        )

    @override
    async def prepare_host(self) -> None:
        """Remove the downloads that a hard stop of the last process interrupted."""
        await super().prepare_host()
        await asyncio.to_thread(self._remove_partial_downloads)

    def _remove_partial_downloads(self) -> None:
        images = Path(self._settings.qemu_image_cache_dir)
        for directory in (images, self._windows.cache_dir):
            for partial in directory.glob("*.tmp"):
                partial.unlink(missing_ok=True)
                logger.info("qemu_partial_download_removed", path=str(partial))

    def _ensure_ubuntu_cloud_image(self, version: str) -> Path:
        """Return a cached Ubuntu cloud image, downloading it on first use."""
        normalized_version = version.strip()
        if not re.fullmatch(r"\d{2}\.\d{2}", normalized_version):
            raise RuntimeError(
                f"Unsupported Ubuntu base distro '{version}'. "
                "Use values like 'ubuntu:22.04' or 'ubuntu:24.04'."
            )

        images_dir = Path(self._settings.qemu_image_cache_dir)
        self._ensure_host_directory(
            images_dir,
            writable_hint=f"sudo install -d -o $USER -g $USER -m 711 '{images_dir}'",
        )
        target = images_dir / f"ubuntu-{normalized_version}-server-cloudimg-amd64.img"

        def validate(path: Path) -> None:
            if path.is_symlink():
                raise RuntimeError("Symlink cloud image refused")
            proc = run_host_program(
                [host_program("qemu-img"), "info", "--output=json", str(path)],
                timeout=60,
            )
            info = json.loads(proc.stdout)
            if info.get("format") != "qcow2" or info.get("backing-filename"):
                raise RuntimeError(
                    "Cached cloud image is invalid; preserve for inspection"
                )

        if target.exists():
            validate(target)
            return target

        url = (
            "https://cloud-images.ubuntu.com/releases/server/"
            f"{normalized_version}/release/"
            f"ubuntu-{normalized_version}-server-cloudimg-amd64.img"
        )
        tmp_target = target.with_suffix(f"{target.suffix}.{uuid.uuid4().hex}.tmp")
        try:
            with tmp_target.open("wb") as f:
                download(url, f, timeout=300)
            validate(tmp_target)
            tmp_target.chmod(IMAGE_FILE_MODE)
            with tmp_target.open("rb") as downloaded:
                os.fsync(downloaded.fileno())
            try:
                os.link(tmp_target, target)
            except FileExistsError:
                # Another downloader may have published this distro meanwhile.
                # Never replace an inode which may already back an active VM.
                validate(target)
            tmp_target.unlink()
            directory = os.open(images_dir, os.O_DIRECTORY)
            try:
                os.fsync(directory)
            finally:
                os.close(directory)
        except Exception as exc:
            if tmp_target.exists():
                tmp_target.unlink()
            raise RuntimeError(
                f"Failed to download Ubuntu cloud image for {normalized_version}: {exc}"
            ) from exc

        logger.info(
            "qemu_base_image_downloaded",
            version=normalized_version,
            path=str(target),
            url=url,
        )
        return target

    async def _create_cloud_init_iso(
        self,
        instance_id: str,
        vm_ip: str | None = None,
        gateway: str | None = None,
        *,
        guest: GuestOS | None = None,
        action: str = "boot",
    ) -> Path:
        """Create the NoCloud seed ISO (volume ``cidata``) for VM bootstrap.

        The guest strategy decides the files: cloud-init ``user-data``,
        ``meta-data`` and a static ``network-config`` for Linux, ``meta-data``
        plus ``opencuria.json`` for the Windows bootstrap. ``action`` is
        ``generalize`` only for disposable copies that are prepared for capture.

        Each new seed has its own bootstrap identity, independent of the
        stable workspace ID. This invalidates cached bootstrap state in
        captured images, including same-workspace resets. Normal starts
        reuse the existing ISO and therefore keep their bootstrap identity.
        """
        guest = guest or guest_for(LINUX)
        iso_path = self._cloud_init_iso_path(instance_id)
        work_dir = self._disk_dir / f"{instance_id}-cloud-init"
        public_key = await asyncio.to_thread(self._get_ssh_public_key)
        files = guest.seed_files(
            SeedSpec(
                bootstrap_id=str(uuid.uuid4()),
                public_key=public_key,
                vm_ip=vm_ip,
                gateway=gateway,
                action="generalize" if action == "generalize" else "boot",
            )
        )

        def write_seed() -> list[str]:
            work_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
            paths: list[str] = []
            for name, content in files.items():
                (work_dir / name).write_text(content)
                paths.append(str(work_dir / name))
            return paths

        files_to_include = await asyncio.to_thread(write_seed)

        await run_tool(
            [
                _iso_tool(),
                "-output",
                str(iso_path),
                "-volid",
                "cidata",
                "-joliet",
                "-rock",
                *files_to_include,
            ],
            failure="Failed to create cloud-init ISO",
        )

        # libvirt hands the ISO to the QEMU user while the domain runs.
        await asyncio.to_thread(iso_path.chmod, FILE_MODE)

        # Clean up temp dir
        await asyncio.to_thread(shutil.rmtree, work_dir, ignore_errors=True)
        return iso_path
