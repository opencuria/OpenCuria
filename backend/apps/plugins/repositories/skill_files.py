"""Persistence of skill folders: content-addressed blobs and file rows."""

from __future__ import annotations

import uuid
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import datetime

from django.db.models import Exists, OuterRef

from apps.plugins.models import PluginSkill, PluginSkillFile, SkillBlob


@dataclass(frozen=True)
class FileRow:
    """A supporting file of a skill to store: path, blob hash and mode."""

    path: str
    sha256: str
    executable: bool = False


@dataclass(frozen=True)
class StoredFile:
    """A stored supporting file without its bytes."""

    skill_id: uuid.UUID
    path: str
    sha256: str
    size: int
    executable: bool


class SkillBlobRepository:
    """Data access for SkillBlob records."""

    @staticmethod
    def store(*, sha256: str, data: bytes, using: str = "default") -> SkillBlob:
        """Return the blob with this hash, creating it on first sight."""
        blob, _ = SkillBlob.objects.using(using).get_or_create(
            sha256=sha256, defaults={"size": len(data), "data": data}
        )
        return blob

    @staticmethod
    def sizes(hashes: Iterable[str]) -> dict[str, int]:
        """Return the size of every stored blob among *hashes*."""
        wanted = set(hashes)
        if not wanted:
            return {}
        return dict(
            SkillBlob.objects.filter(sha256__in=wanted).values_list("sha256", "size")
        )

    @staticmethod
    def read(hashes: Iterable[str]) -> dict[str, bytes]:
        """Return the bytes of the stored blobs among *hashes*."""
        wanted = set(hashes)
        if not wanted:
            return {}
        return {
            sha: bytes(data)
            for sha, data in SkillBlob.objects.filter(sha256__in=wanted).values_list(
                "sha256", "data"
            )
        }

    @staticmethod
    def prune_unused(*, created_before: datetime, using: str = "default") -> int:
        """Delete blobs no file uses that are older than *created_before*.

        Fresh blobs are kept: an editor uploads them before it saves.
        """
        used = PluginSkillFile.objects.using(using).filter(blob_id=OuterRef("pk"))
        deleted, _ = (
            SkillBlob.objects.using(using)
            .filter(created_at__lt=created_before)
            .exclude(Exists(used))
            .delete()
        )
        return deleted


class PluginSkillFileRepository:
    """Data access for PluginSkillFile records."""

    @staticmethod
    def list_for_skills(skill_ids: Sequence[uuid.UUID]) -> list[StoredFile]:
        """Return the files of *skill_ids*, ordered by skill and path."""
        if not skill_ids:
            return []
        rows = (
            PluginSkillFile.objects.filter(skill_id__in=list(skill_ids))
            .order_by("skill_id", "path")
            .values_list("skill_id", "path", "blob__sha256", "blob__size", "executable")
        )
        return [StoredFile(*row) for row in rows]

    @staticmethod
    def get_blob(skill_id: uuid.UUID, path: str) -> SkillBlob | None:
        """Return the blob of one file of a skill."""
        row = (
            PluginSkillFile.objects.filter(skill_id=skill_id, path=path)
            .select_related("blob")
            .first()
        )
        return None if row is None else row.blob

    @staticmethod
    def replace_for_skill(
        skill: PluginSkill, files: Sequence[FileRow], *, using: str = "default"
    ) -> None:
        """Make the skill's files exactly *files* (blobs must exist)."""
        rows = PluginSkillFile.objects.using(using)
        blob_ids = dict(
            SkillBlob.objects.using(using)
            .filter(sha256__in={item.sha256 for item in files})
            .values_list("sha256", "id")
        )
        existing = {row.path: row for row in rows.filter(skill=skill)}
        wanted = {item.path for item in files}
        stale = [row.id for path, row in existing.items() if path not in wanted]
        if stale:
            rows.filter(id__in=stale).delete()
        for item in files:
            blob_id = blob_ids[item.sha256]
            row = existing.get(item.path)
            if row is None:
                rows.create(
                    skill=skill,
                    path=item.path,
                    blob_id=blob_id,
                    executable=item.executable,
                )
            elif row.blob_id != blob_id or row.executable != item.executable:
                row.blob_id = blob_id
                row.executable = item.executable
                row.save(update_fields=["blob", "executable"])
