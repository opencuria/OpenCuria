"""Crash-safe publication of images with verified manifests."""

from __future__ import annotations

import asyncio
import json
import os
import uuid
from pathlib import Path

from ..recovery import RecoveryConflictError
from .guest_os import guest_for
from .lifecycle import QemuLifecycle
from .storage import FILE_MODE, sha256_digest, storage_mutation


class QemuPublication(QemuLifecycle):
    """Publish, verify and recover image files under the managed roots."""

    def _publication_digest(self, path: Path) -> str:
        """Cache content verification only for unchanged regular publications.

        Open without following symlinks and compare descriptor/path stat before
        and after reading. ctime prevents same-size/mtime replacement reuse.
        No cache is used for active workspace disks or mutable image info.
        """
        import os
        import stat
        import threading

        # Initialized lazily for runtimes constructed without __init__ in tests.
        if not hasattr(self, "_publication_hash_lock"):
            self._publication_hash_cache = {}
            self._publication_hash_lock = threading.Lock()

        def identity(value):
            return (
                value.st_dev,
                value.st_ino,
                value.st_size,
                value.st_mtime_ns,
                value.st_ctime_ns,
            )

        with self._publication_hash_lock:
            before = path.stat(follow_symlinks=False)
            if not stat.S_ISREG(before.st_mode):
                raise ValueError("Publication is not a regular file")
            key = str(path.absolute())
            signature = identity(before)
            cached = self._publication_hash_cache.get(key)
            fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
            with os.fdopen(fd, "rb") as stream:
                opened = os.fstat(stream.fileno())
                if not stat.S_ISREG(opened.st_mode) or identity(opened) != signature:
                    raise ValueError("Publication changed during inspection")
                digest = (
                    cached[1]
                    if cached and cached[0] == signature
                    else sha256_digest(stream)
                )
                if (
                    identity(os.fstat(stream.fileno())) != signature
                    or identity(path.stat(follow_symlinks=False)) != signature
                ):
                    self._publication_hash_cache.pop(key, None)
                    raise ValueError("Publication changed during verification")
            # Bound memory even if an operator creates many immutable images.
            if len(self._publication_hash_cache) >= 1024:
                self._publication_hash_cache.clear()
            self._publication_hash_cache[key] = (signature, digest)
            return digest

    def _publication_stage(self, target: Path, operation_id: str) -> Path:
        """Locate one operation's private staging area without searching storage."""
        key = uuid.uuid5(uuid.NAMESPACE_URL, operation_id + ":" + str(target))
        return target.parent / f".publication-{key}"

    def _reserve_image_publication(
        self, target: Path, manifest: dict, ownership: dict | None = None
    ) -> dict:
        """Persist directory ownership before creating any conversion output."""
        stage = self._publication_stage(target, str(manifest["operation_id"]))
        stage.mkdir(mode=0o700)
        stat = stage.stat()
        if ownership is not None:
            ownership["directory_identity"] = [stat.st_dev, stat.st_ino]
        intent = {
            "version": 1,
            "operation_id": manifest["operation_id"],
            "image_instance_id": manifest.get("image_instance_id", ""),
            "target": str(target),
            "directory_identity": [stat.st_dev, stat.st_ino],
            "disk_identity": None,
            "marker_identity": None,
        }

        def save(first: bool = False) -> None:
            path = stage / ("intent.json" if first else "intent.next")
            with path.open("x") as stream:
                json.dump(intent, stream)
                stream.flush()
                os.fsync(stream.fileno())
            if not first:
                os.replace(path, stage / "intent.json")
            for directory in (stage, target.parent):
                fd = os.open(directory, os.O_DIRECTORY)
                try:
                    os.fsync(fd)
                finally:
                    os.close(fd)

        save(first=True)
        for name, identity_field in (
            ("disk.part", "disk_identity"),
            ("manifest.part", "marker_identity"),
        ):
            with (stage / name).open("xb") as stream:
                stat = os.fstat(stream.fileno())
                intent[identity_field] = [stat.st_dev, stat.st_ino]
                if ownership is not None:
                    ownership.setdefault("files", {})[str(stage / name)] = (
                        stat.st_dev,
                        stat.st_ino,
                    )
            anchor = stage / (name + ".owner")
            os.link(stage / name, anchor)
            if ownership is not None:
                ownership["files"][str(anchor)] = (stat.st_dev, stat.st_ino)
        save()
        return intent

    @storage_mutation
    async def recover_image_publication(self, identity: dict) -> None:
        """Clean only a quiescent journal attempt's attested staging resources.

        The caller joins disk helpers before invoking recovery. Staged outputs
        never serve as backing images, but explicit external references still
        appear in the complete inventory and prevent their removal.
        """
        operation_id = identity.get("operation_id")
        image_instance_id = identity.get("image_instance_id")
        if not operation_id or not image_instance_id:
            return
        reference = identity.get("image_path")
        if not reference:
            reference = (
                str(self._build_image_dir / f"{image_instance_id}.qcow2")
                if identity.get("failure_event") == "image:build_failed"
                else image_instance_id
            )
        target = self._managed_image_path(reference)
        stage = self._publication_stage(target, operation_id)
        if not stage.exists():
            return

        def metadata_only() -> bool:
            import stat as stat_module

            if stage.is_symlink():
                raise RecoveryConflictError(
                    "Publication staging ownership is unverified"
                )
            entries = list(stage.iterdir())
            if not entries:
                # rmdir is atomic and cannot remove newly appearing contents.
                stage.rmdir()
                fd = os.open(target.parent, os.O_DIRECTORY)
                try:
                    os.fsync(fd)
                finally:
                    os.close(fd)
                return True
            # Death before the initial intent commit cannot have started a
            # converter. Keep unverified metadata, but close its execution;
            # it must not turn an interrupted reservation into a live fence.
            return all(
                path.name in {"intent.json", "intent.next"}
                and stat_module.S_ISREG(path.lstat().st_mode)
                for path in entries
            )

        if await asyncio.to_thread(metadata_only):
            return

        def load() -> dict:
            import stat as stat_module

            if stage.is_symlink() or (stage / "intent.json").is_symlink():
                raise RecoveryConflictError(
                    "Publication staging ownership is unverified"
                )
            try:
                intent = json.loads((stage / "intent.json").read_text())
            except (FileNotFoundError, ValueError, UnicodeError) as error:
                raise RecoveryConflictError(
                    "Publication staging intent cannot be verified"
                ) from error
            if not isinstance(intent, dict):
                raise RecoveryConflictError(
                    "Publication staging intent cannot be verified"
                )
            stat = stage.stat()
            if (
                intent.get("version") != 1
                or intent.get("operation_id") != operation_id
                or intent.get("image_instance_id") != image_instance_id
                or intent.get("target") != str(target)
                or intent.get("directory_identity") != [stat.st_dev, stat.st_ino]
            ):
                raise RecoveryConflictError("Publication staging identity mismatch")
            for name, identity_field in (
                ("disk.part", "disk_identity"),
                ("manifest.part", "marker_identity"),
            ):
                path = stage / name
                anchor = stage / (name + ".owner")
                expected = intent.get(identity_field)
                existing = {}
                for child in (path, anchor):
                    try:
                        stat = child.lstat()
                    except FileNotFoundError:
                        continue
                    existing[child] = stat
                    if (
                        not stat_module.S_ISREG(stat.st_mode)
                        or (expected is None and stat.st_size != 0)
                        or (
                            expected is not None
                            and expected != [stat.st_dev, stat.st_ino]
                        )
                    ):
                        raise RecoveryConflictError(
                            "Publication staging file ownership changed"
                        )
                if path in existing and expected is not None and anchor not in existing:
                    raise RecoveryConflictError(
                        "Publication staging anchor ownership changed"
                    )
            if {path.name for path in stage.iterdir()} - {
                "intent.json",
                "intent.next",
                "disk.part",
                "manifest.part",
                "disk.part.owner",
                "manifest.part.owner",
            }:
                raise RecoveryConflictError("Unexpected publication staging resources")
            return intent

        intent = await asyncio.to_thread(load)
        scan = await self.inventory()
        if not scan.complete:
            raise RuntimeError("Incomplete inventory blocks publication cleanup")
        staged_paths = {
            str(stage / name)
            for name in (
                "disk.part",
                "manifest.part",
                "disk.part.owner",
                "manifest.part.owner",
                "intent.json",
                "intent.next",
            )
        }
        if any(
            staged_paths.intersection(resource.dependencies)
            for resource in scan.resources
        ):
            raise RuntimeError("Publication staging has physical dependents")
        marker = target.with_suffix(".manifest.json")
        published = next(
            (
                resource
                for resource in scan.resources
                if resource.resource_id == str(target)
            ),
            None,
        )
        committed = (
            published is not None
            and published.state == "ready"
            and published.metadata.get("operation_id") == operation_id
            and published.metadata.get("image_instance_id") == image_instance_id
        )
        if marker.exists() and not committed:
            raise RecoveryConflictError("Publication commit cannot be verified")
        if target.exists() and not committed:
            stat = await asyncio.to_thread(target.lstat)
            if intent.get("disk_identity") != [stat.st_dev, stat.st_ino]:
                raise RecoveryConflictError("Unpublished target ownership changed")
            if any(str(target) in resource.dependencies for resource in scan.resources):
                raise RuntimeError("Unpublished target has physical dependents")

        def cleanup() -> None:
            # Revalidate after inspection and before removing the exact inodes.
            load()
            if target.exists() and not committed:
                stat = target.lstat()
                if intent.get("disk_identity") != [stat.st_dev, stat.st_ino]:
                    raise RecoveryConflictError("Unpublished target ownership changed")
                target.unlink()
            for name in (
                "disk.part",
                "manifest.part",
                "disk.part.owner",
                "manifest.part.owner",
            ):
                (stage / name).unlink(missing_ok=True)
            # Ownership metadata must outlive durable removal of every output.
            # A crash cannot resurrect a disk after its intent has disappeared.
            for directory in (stage, target.parent):
                fd = os.open(directory, os.O_DIRECTORY)
                try:
                    os.fsync(fd)
                finally:
                    os.close(fd)
            (stage / "intent.next").unlink(missing_ok=True)
            (stage / "intent.json").unlink()
            stage.rmdir()
            fd = os.open(target.parent, os.O_DIRECTORY)
            try:
                os.fsync(fd)
            finally:
                os.close(fd)

        await asyncio.to_thread(cleanup)

    @storage_mutation
    async def _publish_image(
        self, disk: Path, target: Path, manifest: dict, *, compress: bool | None = None
    ) -> dict:
        """Publish an immutable image or roll back this attempt's owned files.

        A committed marker keeps its disk even if the final directory fsync
        fails: journal recovery can validate and recover that publication.
        Ordinary conversion/commit failures must not leave truncated files that
        make every subsequent inventory and unrelated deletion fail.
        """
        target = self._managed_image_path(str(target))
        marker = target.with_suffix(".manifest.json")
        if target.exists() or marker.exists():
            raise FileExistsError("Publication target already exists")
        stage = self._publication_stage(target, str(manifest["operation_id"]))
        temp = stage / "disk.part"
        tmp_marker = stage / "manifest.part"
        stage_identity = None
        owned: dict[Path, tuple[int, int]] = {}
        marker_published = False

        def reserve() -> None:
            nonlocal stage_identity
            # The exclusive directory prevents cleanup from claiming a preexisting
            # attempt. No disk output exists until its initial intent is durable.
            ownership = {}
            try:
                self._reserve_image_publication(target, manifest, ownership)
            finally:
                stage_identity = ownership.get("directory_identity")
                owned.update(
                    {
                        Path(path): identity
                        for path, identity in ownership.get("files", {}).items()
                    }
                )

        def cleanup() -> None:
            for path, identity in owned.items():
                if marker_published and path == target:
                    continue
                try:
                    stat = path.lstat()
                except FileNotFoundError:
                    continue
                if (stat.st_dev, stat.st_ino) != identity:
                    raise RuntimeError("Publication cleanup ownership changed")
                path.unlink()
            if stage_identity is not None:
                stat = stage.lstat()
                if stage_identity != [stat.st_dev, stat.st_ino]:
                    raise RuntimeError("Publication staging ownership changed")
                for path in (stage, target.parent):
                    fd = os.open(path, os.O_DIRECTORY)
                    try:
                        os.fsync(fd)
                    finally:
                        os.close(fd)
                (stage / "intent.next").unlink(missing_ok=True)
                (stage / "intent.json").unlink(missing_ok=True)
                stage.rmdir()
            directory = os.open(target.parent, os.O_DIRECTORY)
            try:
                os.fsync(directory)
            finally:
                os.close(directory)

        def commit(info: dict) -> dict:
            nonlocal marker_published
            # Owner-only; libvirt hands images to the QEMU user while in use.
            temp.chmod(FILE_MODE)
            with temp.open("rb") as stream:
                os.fsync(stream.fileno())
            os.link(temp, target)  # exclusive, never replaces a published inode
            owned[target] = owned[temp]
            published = {
                **manifest,
                "sha256": self._publication_digest(target),
                "version": 1,
                "image_path": str(target),
                "size_bytes": target.stat().st_size,
                "self_contained": True,
                "virtual_size_bytes": int(info["virtual-size"]),
                "min_disk_size_gb": (int(info["virtual-size"]) + 1024**3 - 1)
                // 1024**3,
            }
            directory = os.open(target.parent, os.O_DIRECTORY)
            try:
                os.fsync(directory)
                with tmp_marker.open("w") as stream:
                    json.dump(published, stream)
                    stream.flush()
                    os.fsync(stream.fileno())
                os.link(tmp_marker, marker)
                marker_published = True
                os.fsync(directory)
            finally:
                os.close(directory)
            return published

        try:
            await asyncio.to_thread(reserve)
            if compress is None:
                compress = guest_for(manifest.get("guest_os")).compress_publication
            # Large guests (Windows) are stored compressed; overlays stay raw.
            compression = ["-c", "-o", "compression_type=zstd"] if compress else []
            proc = await asyncio.create_subprocess_exec(
                "qemu-img",
                "convert",
                "-f",
                "qcow2",
                "-O",
                "qcow2",
                *compression,
                str(disk),
                str(temp),
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            await proc.communicate()
            if proc.returncode:
                raise RuntimeError("Image conversion failed")
            info = await self._image_info(temp)
            if info.get("backing-filename") or info.get("full-backing-filename"):
                raise RuntimeError("Published image must be self-contained")
            proc = await asyncio.create_subprocess_exec(
                "qemu-img",
                "check",
                str(temp),
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            await proc.communicate()
            if proc.returncode:
                raise RuntimeError("Image integrity check failed")
            return await asyncio.to_thread(commit, info)
        finally:
            await asyncio.to_thread(cleanup)
