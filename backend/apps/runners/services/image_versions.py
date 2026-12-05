"""Version presentation and captured-image management."""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from typing import TYPE_CHECKING, TypedDict

from apps.runners.models.images import CapturedImage, ImageBuildJob, ImageInstance
from apps.runners.repositories.image_lines import ImageLine, ImageLineRepository
from common.exceptions import ConflictError, NotFoundError

from .image_retention import ImageRetentionService

if TYPE_CHECKING:
    from collections.abc import Iterable

    from apps.accounts.models import User


class VersionRef(TypedDict):
    """Compact description of the version a workspace is based on."""

    id: uuid.UUID
    line_kind: str
    line_id: uuid.UUID
    name: str
    version: int | None
    message: str
    status: str
    latest_id: uuid.UUID | None
    latest_version: int | None
    update_available: bool


class VersionExtra(TypedDict):
    """Latest, retention and usage facts of one version."""

    version: int | None
    message: str
    is_latest: bool
    retention: str | None
    workspace_count: int
    captured_image_id: uuid.UUID | None
    line_kind: str


class CapturedImageView(TypedDict):
    """One captured image line with its versions and their facts."""

    line: CapturedImage
    versions: list[ImageInstance]
    extras: dict[uuid.UUID, VersionExtra]
    latest: ImageInstance | None
    total_size_bytes: int
    workspace_count: int


@dataclass
class _VersionFacts:
    """Request-local facts shared by version rows and their owning lines."""

    extras: dict[uuid.UUID, VersionExtra]
    latest: dict[tuple[str, uuid.UUID], ImageInstance | None]


class ImageVersionService:
    """Answer "which version is this, is it latest, will it be kept?"."""

    def __init__(self) -> None:
        self.lines = ImageLineRepository

    def version_ref(self, image: ImageInstance | None) -> VersionRef | None:
        """Describe the version a workspace is based on."""
        if image is None:
            return None
        return self.version_refs([image])[image.id]

    def version_refs(self, images: list[ImageInstance]) -> dict[uuid.UUID, VersionRef]:
        """Describe current/pending versions with latest reads shared per line."""
        images_by_id = {image.id: image for image in images}
        lines = self.lines.lines_for_images(list(images_by_id.values()))
        latest = self.lines.latest_many(list(set(lines.values())))
        return {
            image.id: self._version_ref(
                image, lines[image.id], latest.get(lines[image.id])
            )
            for image in images_by_id.values()
        }

    @staticmethod
    def _version_ref(
        image: ImageInstance,
        line: ImageLine,
        latest: ImageInstance | None,
    ) -> VersionRef:
        """Present one version using the line's selected latest generation."""
        return VersionRef(
            id=image.id,
            line_kind=line.kind,
            line_id=line.id,
            name=line.name,
            version=image.generation,
            message=image.message,
            status=image.status,
            latest_id=latest.id if latest else None,
            latest_version=latest.generation if latest else None,
            update_available=bool(latest and latest.id != image.id),
        )

    def version_extras(
        self, images: Iterable[ImageInstance]
    ) -> dict[uuid.UUID, VersionExtra]:
        """Compute latest/retention/usage facts per image, once per line."""
        return self._version_facts(images).extras

    def _version_facts(
        self,
        images: Iterable[ImageInstance],
        *,
        requested_lines: list[ImageLine] | None = None,
    ) -> _VersionFacts:
        """Read the requested lines' latest, retention and pin facts in batches."""
        images = list(images)
        if not images:
            latest = self.lines.latest_many(requested_lines or [])
            return _VersionFacts(
                extras={},
                latest={(line.kind, line.id): image for line, image in latest.items()},
            )
        lines: dict[ImageLine, list[ImageInstance]] = {
            line: [] for line in requested_lines or []
        }
        extras: dict[uuid.UUID, VersionExtra] = {}
        for image in images:
            lines.setdefault(self.lines.line_of(image), []).append(image)
        usage = self.lines.pin_counts(i.id for i in images)
        keep_by_org = {
            org_id: ImageRetentionService.keep_for(org_id)
            for org_id in {
                members[0].runner.organization_id
                for members in lines.values()
                if members
            }
        }
        latest_by_line = self.lines.latest_many(list(lines))
        labels_by_line = ImageRetentionService.retention_labels_many(
            {
                line: keep_by_org[members[0].runner.organization_id]
                for line, members in lines.items()
                if members
            },
            latest_by_line,
        )
        for line, members in lines.items():
            if not members:
                continue
            labels = labels_by_line[line]
            latest = latest_by_line[line]
            for image in members:
                extras[image.id] = self._extra(
                    image, line, labels, usage.get(image.id, 0)
                )
                extras[image.id]["is_latest"] = bool(latest and latest.id == image.id)
        return _VersionFacts(
            extras=extras,
            latest={
                (line.kind, line.id): image for line, image in latest_by_line.items()
            },
        )

    @staticmethod
    def _extra(
        image: ImageInstance,
        line: ImageLine,
        labels: dict[uuid.UUID, str],
        workspace_count: int,
    ) -> VersionExtra:
        """Version facts; usage is a count because workspace names are private."""
        return VersionExtra(
            version=image.generation,
            message=image.message,
            is_latest=False,
            retention=labels.get(image.id),
            workspace_count=workspace_count,
            captured_image_id=image.captured_image_id,
            line_kind=line.kind,
        )

    def definition_versions(self, build: ImageBuildJob) -> list[ImageInstance]:
        """Return the non-deleted versions (generations) of one runner build."""
        return self.lines.version_rows(
            ImageLine("definition", build.id, "", build.runner_id)
        )

    def list_captured_images(
        self, user: User, org_id: uuid.UUID
    ) -> list[CapturedImageView]:
        """List a user's captured images with all versions, newest first."""
        lines = list(self.lines.captured_lines(org_id, user.id))
        if not lines:
            return []
        refs = [
            ImageLine("captured", line.id, line.name, line.runner_id) for line in lines
        ]
        versions = self.lines.version_rows_for_lines(refs)
        facts = self._version_facts(versions, requested_lines=refs)
        by_line: dict[uuid.UUID, list[ImageInstance]] = {line.id: [] for line in lines}
        for version in versions:
            if version.captured_image_id is not None:
                by_line[version.captured_image_id].append(version)
        return [
            self._captured_image_view(line, by_line[line.id], facts) for line in lines
        ]

    def captured_image(self, line: CapturedImage) -> CapturedImageView:
        """Describe a captured image with its versions and usage."""
        ref = ImageLine("captured", line.id, line.name, line.runner_id)
        versions = self.lines.version_rows(ref)
        facts = self._version_facts(versions, requested_lines=[ref])
        return self._captured_image_view(line, versions, facts)

    @staticmethod
    def _captured_image_view(
        line: CapturedImage,
        versions: list[ImageInstance],
        facts: _VersionFacts,
    ) -> CapturedImageView:
        """Assemble one line from the request's batched version facts."""
        extras = {version.id: facts.extras[version.id] for version in versions}
        latest = facts.latest.get(("captured", line.id))
        return CapturedImageView(
            line=line,
            versions=versions,
            extras=extras,
            latest=latest,
            total_size_bytes=sum(v.size_bytes or 0 for v in versions),
            workspace_count=sum(e["workspace_count"] for e in extras.values()),
        )

    def owned_captured_image(
        self, user: User, org_id: uuid.UUID, line_id: uuid.UUID
    ) -> CapturedImage:
        """Return a captured image the user owns, or raise NotFoundError."""
        line = self.lines.captured_line(line_id, org_id)
        if line is None or line.created_by_id != user.id or line.status == "deleted":
            raise NotFoundError("Captured image", str(line_id))
        return line

    def rename_captured_image(
        self, user: User, org_id: uuid.UUID, line_id: uuid.UUID, name: str
    ) -> CapturedImageView:
        """Rename an owned captured image."""
        name = (name or "").strip()
        if not name:
            raise ConflictError("Name must not be empty")
        line = self.owned_captured_image(user, org_id, line_id)
        self.lines.rename_captured(line.id, name[:255])
        line.name = name[:255]
        return self.captured_image(line)

    def latest_captured_version(
        self, user: User, org_id: uuid.UUID, line_id: uuid.UUID
    ) -> ImageInstance:
        """Return the version a new workspace from this captured image uses."""
        line = self.owned_captured_image(user, org_id, line_id)
        latest = self.lines.latest(
            ImageLine("captured", line.id, line.name, line.runner_id)
        )
        if latest is None:
            raise ConflictError("This image has no ready version")
        return latest
