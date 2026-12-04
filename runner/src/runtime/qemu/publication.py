"""Crash-safe publication of images with verified manifests."""

from __future__ import annotations

import asyncio
import json
import os
import stat as stat_module
import uuid
from dataclasses import dataclass, field
from pathlib import Path

from src.runtime.base import RuntimeInventory
from src.runtime.json_values import JsonObject, is_json_object
from src.runtime.recovery import RecoveryConflictError

from .guest_os import guest_for
from .lifecycle import QemuLifecycle
from .storage import IMAGE_FILE_MODE, sha256_digest, storage_mutation

#: The staged outputs of one attempt and their ownership anchors.
_STAGED_FILES = ("disk.part", "manifest.part", "disk.part.owner", "manifest.part.owner")
#: The attempt's intent journal (``intent.next`` replaces ``intent.json``).
_INTENT_FILES = ("intent.json", "intent.next")
#: Staged outputs and the intent field holding each one's inode identity.
_IDENTITY_FIELDS = (
    ("disk.part", "disk_identity"),
    ("manifest.part", "marker_identity"),
)


def _fsync_directory(path: Path) -> None:
    """Persist the entries of directory *path*."""
    fd = os.open(path, os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _identity(status: os.stat_result) -> list[int]:
    """Return the ``[device, inode]`` identity the intent journal records."""
    return [status.st_dev, status.st_ino]


@dataclass
class _Ownership:
    """Inodes one publication attempt created and may therefore remove."""

    directory_identity: list[int] | None = None
    files: dict[str, tuple[int, int]] = field(
        default_factory=dict[str, tuple[int, int]]
    )


@dataclass(frozen=True)
class _Attempt:
    """One journaled publication attempt: its target and staging directory."""

    target: Path
    stage: Path
    operation_id: str
    image_instance_id: str


def _close_empty_stage(attempt: _Attempt) -> bool:
    """Remove an empty stage; whether the attempt never started a converter."""
    stage = attempt.stage
    if stage.is_symlink():
        raise RecoveryConflictError("Publication staging ownership is unverified")
    entries = list(stage.iterdir())
    if not entries:
        # rmdir is atomic and cannot remove newly appearing contents.
        stage.rmdir()
        _fsync_directory(attempt.target.parent)
        return True
    # Death before the initial intent commit cannot have started a
    # converter. Keep unverified metadata, but close its execution;
    # it must not turn an interrupted reservation into a live fence.
    return all(
        path.name in _INTENT_FILES and stat_module.S_ISREG(path.lstat().st_mode)
        for path in entries
    )


def _check_staged_file(path: Path, anchor: Path, expected: object) -> None:
    """Require a staged output and its anchor to be the journaled inode."""
    existing: set[Path] = set()
    for child in (path, anchor):
        try:
            status = child.lstat()
        except FileNotFoundError:
            continue
        existing.add(child)
        if (
            not stat_module.S_ISREG(status.st_mode)
            or (expected is None and status.st_size != 0)
            or (expected is not None and expected != _identity(status))
        ):
            raise RecoveryConflictError("Publication staging file ownership changed")
    if path in existing and expected is not None and anchor not in existing:
        raise RecoveryConflictError("Publication staging anchor ownership changed")


def _load_intent(attempt: _Attempt) -> JsonObject:
    """Read the attempt's intent and verify every staged inode against it."""
    stage = attempt.stage
    if stage.is_symlink() or (stage / "intent.json").is_symlink():
        raise RecoveryConflictError("Publication staging ownership is unverified")
    try:
        intent = json.loads((stage / "intent.json").read_text())
    except (FileNotFoundError, ValueError, UnicodeError) as error:
        raise RecoveryConflictError(
            "Publication staging intent cannot be verified"
        ) from error
    if not is_json_object(intent):
        raise RecoveryConflictError("Publication staging intent cannot be verified")
    if (
        intent.get("version") != 1
        or intent.get("operation_id") != attempt.operation_id
        or intent.get("image_instance_id") != attempt.image_instance_id
        or intent.get("target") != str(attempt.target)
        or intent.get("directory_identity") != _identity(stage.stat())
    ):
        raise RecoveryConflictError("Publication staging identity mismatch")
    for name, identity_field in _IDENTITY_FIELDS:
        _check_staged_file(
            stage / name, stage / (name + ".owner"), intent.get(identity_field)
        )
    if {path.name for path in stage.iterdir()} - {*_INTENT_FILES, *_STAGED_FILES}:
        raise RecoveryConflictError("Unexpected publication staging resources")
    return intent


def _committed(attempt: _Attempt, scan: RuntimeInventory) -> bool:
    """Check the inventory; whether the attempt's publication is committed."""
    staged_paths = {
        str(attempt.stage / name) for name in (*_STAGED_FILES, *_INTENT_FILES)
    }
    if any(
        staged_paths.intersection(resource.dependencies) for resource in scan.resources
    ):
        raise RuntimeError("Publication staging has physical dependents")
    published = next(
        (
            resource
            for resource in scan.resources
            if resource.resource_id == str(attempt.target)
        ),
        None,
    )
    return (
        published is not None
        and published.state == "ready"
        and published.metadata.get("operation_id") == attempt.operation_id
        and published.metadata.get("image_instance_id") == attempt.image_instance_id
    )


def _remove_attempt(attempt: _Attempt, intent: JsonObject, *, committed: bool) -> None:
    """Remove the attempt's exact inodes, then its intent and stage."""
    target, stage = attempt.target, attempt.stage
    # Revalidate after inspection and before removing the exact inodes.
    _load_intent(attempt)
    if target.exists() and not committed:
        if intent.get("disk_identity") != _identity(target.lstat()):
            raise RecoveryConflictError("Unpublished target ownership changed")
        target.unlink()
    for name in _STAGED_FILES:
        (stage / name).unlink(missing_ok=True)
    # Ownership metadata must outlive durable removal of every output.
    # A crash cannot resurrect a disk after its intent has disappeared.
    _fsync_directory(stage)
    _fsync_directory(target.parent)
    (stage / "intent.next").unlink(missing_ok=True)
    (stage / "intent.json").unlink()
    stage.rmdir()
    _fsync_directory(target.parent)


class _Publication:
    """The files of one publication attempt and the inodes it owns."""

    def __init__(self, target: Path, stage: Path) -> None:
        self.target = target
        self.marker = target.with_suffix(".manifest.json")
        self.stage = stage
        self.temp = stage / "disk.part"
        self.tmp_marker = stage / "manifest.part"
        self.ownership = _Ownership()
        self.marker_published = False

    def owned(self) -> dict[Path, tuple[int, int]]:
        """Return every owned path with its inode identity."""
        return {Path(path): identity for path, identity in self.ownership.files.items()}

    def commit(self, manifest: JsonObject, info: JsonObject, digest: str) -> JsonObject:
        """Publish the flushed disk under its name, then its marker."""
        published: JsonObject = {
            **manifest,
            "sha256": digest,
            "version": 1,
            "image_path": str(self.target),
            "size_bytes": self.target.stat().st_size,
            "self_contained": True,
            "virtual_size_bytes": int(info["virtual-size"]),
            "min_disk_size_gb": (int(info["virtual-size"]) + 1024**3 - 1) // 1024**3,
        }
        directory = os.open(self.target.parent, os.O_DIRECTORY)
        try:
            os.fsync(directory)
            with self.tmp_marker.open("w") as stream:
                json.dump(published, stream)
                stream.flush()
                os.fsync(stream.fileno())
            os.link(self.tmp_marker, self.marker)
            self.marker_published = True
            os.fsync(directory)
        finally:
            os.close(directory)
        return published

    def link_disk(self) -> None:
        """Make the flushed, read-only disk visible under its final name."""
        # Read-only before it is visible: libvirt hands backing images to
        # the QEMU user, which must never be able to open one for writing.
        self.temp.chmod(IMAGE_FILE_MODE)
        with self.temp.open("rb") as stream:
            os.fsync(stream.fileno())
        os.link(self.temp, self.target)  # exclusive, never replaces an inode
        self.ownership.files[str(self.target)] = self.ownership.files[str(self.temp)]

    def cleanup(self) -> None:
        """Remove this attempt's owned files; a committed disk stays."""
        for path, identity in self.owned().items():
            if self.marker_published and path == self.target:
                continue
            try:
                status = path.lstat()
            except FileNotFoundError:
                continue
            if (status.st_dev, status.st_ino) != identity:
                raise RuntimeError("Publication cleanup ownership changed")
            path.unlink()
        if self.ownership.directory_identity is not None:
            if self.ownership.directory_identity != _identity(self.stage.lstat()):
                raise RuntimeError("Publication staging ownership changed")
            _fsync_directory(self.stage)
            _fsync_directory(self.target.parent)
            (self.stage / "intent.next").unlink(missing_ok=True)
            (self.stage / "intent.json").unlink(missing_ok=True)
            self.stage.rmdir()
        _fsync_directory(self.target.parent)


async def _qemu_img(*args: str) -> int | None:
    """Run ``qemu-img`` with *args*; return its exit status."""
    proc = await asyncio.create_subprocess_exec(
        "qemu-img",
        *args,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    await proc.communicate()
    return proc.returncode


class QemuPublication(QemuLifecycle):
    """Publish, verify and recover image files under the managed roots."""

    def _stored_publication_digest(self, path: Path) -> str:
        """Hash a flushed publication as written and as storage returns it.

        The first pass reads what the converter left in the page cache, the
        second drops the file's clean pages and reads the stored bytes. A
        marker must never certify bytes that storage did not keep: that would
        surface only after eviction as an unrecoverable invalid publication.
        """
        written = self._publication_digest(path)
        with path.open("rb") as stream:
            # Clean pages only: the caller has fsynced the file.
            os.posix_fadvise(stream.fileno(), 0, 0, os.POSIX_FADV_DONTNEED)
            stored = sha256_digest(stream)
        if stored != written:
            raise RuntimeError("Published image bytes differ after the flush")
        return written

    def _publication_stage(self, target: Path, operation_id: str) -> Path:
        """Locate one operation's private staging area without searching storage."""
        key = uuid.uuid5(uuid.NAMESPACE_URL, operation_id + ":" + str(target))
        return target.parent / f".publication-{key}"

    def _reserve_image_publication(
        self,
        target: Path,
        manifest: JsonObject,
        ownership: _Ownership | None = None,
    ) -> JsonObject:
        """Persist directory ownership before creating any conversion output."""
        ownership = ownership if ownership is not None else _Ownership()
        stage = self._publication_stage(target, str(manifest["operation_id"]))
        stage.mkdir(mode=0o700)
        ownership.directory_identity = _identity(stage.stat())
        intent: JsonObject = {
            "version": 1,
            "operation_id": manifest["operation_id"],
            "image_instance_id": manifest.get("image_instance_id", ""),
            "target": str(target),
            "directory_identity": ownership.directory_identity,
            "disk_identity": None,
            "marker_identity": None,
        }

        def save(*, first: bool = False) -> None:
            path = stage / ("intent.json" if first else "intent.next")
            with path.open("x") as stream:
                json.dump(intent, stream)
                stream.flush()
                os.fsync(stream.fileno())
            if not first:
                os.replace(path, stage / "intent.json")
            _fsync_directory(stage)
            _fsync_directory(target.parent)

        save(first=True)
        for name, identity_field in _IDENTITY_FIELDS:
            with (stage / name).open("xb") as stream:
                status = os.fstat(stream.fileno())
                intent[identity_field] = _identity(status)
                ownership.files[str(stage / name)] = (status.st_dev, status.st_ino)
            anchor = stage / (name + ".owner")
            os.link(stage / name, anchor)
            ownership.files[str(anchor)] = (status.st_dev, status.st_ino)
        save()
        return intent

    def _publication_attempt(self, identity: JsonObject) -> _Attempt | None:
        """Return the journaled attempt *identity* names, if it has a stage."""
        operation_id = identity.get("operation_id")
        image_instance_id = identity.get("image_instance_id")
        if not operation_id or not image_instance_id:
            return None
        reference = identity.get("image_path")
        if not reference:
            reference = (
                str(self._build_image_dir / f"{image_instance_id}.qcow2")
                if identity.get("failure_event") == "image:build_failed"
                else image_instance_id
            )
        target = self._managed_image_path(str(reference))
        stage = self._publication_stage(target, str(operation_id))
        if not stage.exists():
            return None
        return _Attempt(target, stage, str(operation_id), str(image_instance_id))

    @storage_mutation
    async def recover_image_publication(self, identity: JsonObject) -> None:
        """Clean only a quiescent journal attempt's attested staging resources.

        The caller joins disk helpers before invoking recovery. Staged outputs
        never serve as backing images, but explicit external references still
        appear in the complete inventory and prevent their removal.
        """
        attempt = self._publication_attempt(identity)
        if attempt is None or await asyncio.to_thread(_close_empty_stage, attempt):
            return
        intent = await asyncio.to_thread(_load_intent, attempt)
        scan = await self.inventory()
        if not scan.complete:
            raise RuntimeError("Incomplete inventory blocks publication cleanup")
        committed = _committed(attempt, scan)
        target = attempt.target
        if target.with_suffix(".manifest.json").exists() and not committed:
            raise RecoveryConflictError("Publication commit cannot be verified")
        if target.exists() and not committed:
            status = await asyncio.to_thread(target.lstat)
            if intent.get("disk_identity") != _identity(status):
                raise RecoveryConflictError("Unpublished target ownership changed")
            if any(str(target) in resource.dependencies for resource in scan.resources):
                raise RuntimeError("Unpublished target has physical dependents")
        await asyncio.to_thread(_remove_attempt, attempt, intent, committed=committed)

    async def _convert_for_publication(
        self, disk: Path, temp: Path, *, compress: bool
    ) -> JsonObject:
        """Convert *disk* into a self-contained, checked image at *temp*."""
        # Large guests (Windows) are stored compressed; overlays stay raw.
        compression = ["-c", "-o", "compression_type=zstd"] if compress else []
        if await _qemu_img(
            "convert", "-f", "qcow2", "-O", "qcow2", *compression, str(disk), str(temp)
        ):
            raise RuntimeError("Image conversion failed")
        info = await self._image_info(temp)
        if info.get("backing-filename") or info.get("full-backing-filename"):
            raise RuntimeError("Published image must be self-contained")
        if await _qemu_img("check", str(temp)):
            raise RuntimeError("Image integrity check failed")
        return info

    @storage_mutation
    async def _publish_image(
        self,
        disk: Path,
        target: Path,
        manifest: JsonObject,
        *,
        compress: bool | None = None,
    ) -> JsonObject:
        """Publish an immutable image or roll back this attempt's owned files.

        A committed marker keeps its disk even if the final directory fsync
        fails: journal recovery can validate and recover that publication.
        Ordinary conversion/commit failures must not leave truncated files that
        make every subsequent inventory and unrelated deletion fail.
        """
        target = self._managed_image_path(str(target))
        if target.exists() or target.with_suffix(".manifest.json").exists():
            raise FileExistsError("Publication target already exists")
        publication = _Publication(
            target, self._publication_stage(target, str(manifest["operation_id"]))
        )

        def commit(info: JsonObject) -> JsonObject:
            publication.link_disk()
            digest = self._stored_publication_digest(target)
            return publication.commit(manifest, info, digest)

        try:
            # The exclusive directory prevents cleanup from claiming a
            # preexisting attempt. No disk output exists until its initial
            # intent is durable.
            await asyncio.to_thread(
                self._reserve_image_publication,
                target,
                manifest,
                publication.ownership,
            )
            if compress is None:
                compress = guest_for(manifest.get("guest_os")).compress_publication
            info = await self._convert_for_publication(
                disk, publication.temp, compress=compress
            )
            return await asyncio.to_thread(commit, info)
        finally:
            await asyncio.to_thread(publication.cleanup)
