"""Image-version retention policy and recovery for captured and definition lines.

Keep the selected latest version plus the configured newest ready versions.
Unused versions outside that window retire through the deletion coordinator;
pins and deletion reservations are checked under the shared runner lock.
"""

from __future__ import annotations

import uuid
from typing import TYPE_CHECKING

import structlog

from apps.runners.domain.deletion import DeletionTarget
from apps.runners.repositories.deletion import DeletionRepository
from apps.runners.repositories.image_lines import (
    ImageLine,
    ImageLineRepository,
    RetentionRepository,
)
from apps.runners.schemas.images import ImageVersionRetention
from common.exceptions import ConflictError, NotFoundError

if TYPE_CHECKING:
    from apps.runners.models.images import CapturedImage, ImageInstance

logger = structlog.get_logger(__name__)

#: Newest ready versions the instance keeps of each of its own lines, like the
#: default of ``Organization.image_versions_to_keep``.
INSTANCE_VERSIONS_TO_KEEP = 2


def _kept_ids(
    ready_ids: list[uuid.UUID], keep: int, latest: ImageInstance | None
) -> set[uuid.UUID]:
    """Apply the retention window to ready ids ordered newest first."""
    return set(ready_ids[: max(keep, 1)]) | ({latest.id} if latest else set())


def _retention_label(
    image_id: uuid.UUID, latest: ImageInstance | None, kept: set[uuid.UUID]
) -> ImageVersionRetention:
    """Label one ready version by the line's latest and the retention window."""
    if latest and image_id == latest.id:
        return "latest"
    return "kept" if image_id in kept else "expires_when_unused"


class ImageRetentionService:
    """Own retention labels, retirement decisions and per-line recovery."""

    @staticmethod
    def keep_for(org_id: uuid.UUID | None) -> int:
        """Return the configured retention of an owner (at least one).

        The instance (``None``) keeps ``INSTANCE_VERSIONS_TO_KEEP`` versions
        of its lines: global recipes built on instance runners.
        """
        if org_id is None:
            return INSTANCE_VERSIONS_TO_KEEP
        keep = RetentionRepository.configured_keep(org_id)
        return max(int(keep or 1), 1)

    @staticmethod
    def retention_labels(
        line: ImageLine, keep: int
    ) -> dict[uuid.UUID, ImageVersionRetention]:
        """Label ready versions ``latest``, ``kept`` or ``expires_when_unused``."""
        latest = ImageLineRepository.latest_many([line])
        return ImageRetentionService.retention_labels_many({line: keep}, latest)[line]

    @staticmethod
    def retention_labels_many(
        keep_by_line: dict[ImageLine, int],
        latest_by_line: dict[ImageLine, ImageInstance | None],
    ) -> dict[ImageLine, dict[uuid.UUID, ImageVersionRetention]]:
        """Label all requested lines with one ordered read of ready version ids."""
        ready = ImageLineRepository.ready_ids_many(list(keep_by_line))
        result: dict[ImageLine, dict[uuid.UUID, ImageVersionRetention]] = {}
        for line, keep in keep_by_line.items():
            ready_ids = ready[(line.kind, line.id)]
            latest = latest_by_line[line]
            kept = _kept_ids(ready_ids, keep, latest)
            result[line] = {
                image_id: _retention_label(image_id, latest, kept)
                for image_id in ready_ids
            }
        return result

    @staticmethod
    def _candidates(line: ImageLine, keep: int) -> list[ImageInstance]:
        """Ready versions outside the retained window that nothing depends on."""
        ready = ImageLineRepository.ready_ids(line, max(keep, 1))
        latest = ImageLineRepository.latest(line)
        kept = _kept_ids(ready, keep, latest)
        expired = ImageLineRepository.ready_versions_excluding(line, kept)
        if not expired:
            return []
        pinned = ImageLineRepository.pin_counts(i.id for i in expired)
        reserved = ImageLineRepository.reserved_image_ids()
        return [
            image
            for image in expired
            if not pinned.get(image.id) and str(image.id) not in reserved
        ]

    @staticmethod
    def apply(line: ImageLine, org_id: uuid.UUID | None) -> list[str]:
        """Request deferred deletion of expired, unused versions of one line."""
        requested: list[str] = []
        keep = ImageRetentionService.keep_for(org_id)
        with RetentionRepository.lock_line(line.runner_id):
            for image in ImageRetentionService._candidates(line, keep):
                try:
                    DeletionRepository.request(
                        DeletionTarget(org_id, "image", image.id), None, mode="deferred"
                    )
                except (ConflictError, NotFoundError):
                    continue
                requested.append(str(image.id))
        if requested:
            logger.info(
                "image_versions_expired",
                line_kind=line.kind,
                line_id=str(line.id),
                image_ids=requested,
            )
        return requested

    @staticmethod
    def tick() -> list[str]:
        """Apply retention to every line; one bad line never blocks the others."""
        requested: list[str] = []
        for line, org_id in RetentionRepository.lines():
            try:
                requested += ImageRetentionService.apply(line, org_id)
            except Exception:
                logger.exception(
                    "image_retention_failed",
                    line_kind=line.kind,
                    line_id=str(line.id),
                    secret_safe=True,
                )
        for line in RetentionRepository.pending_lines():
            try:
                requested += ImageRetentionService.heal(line)
            except Exception:
                logger.exception(
                    "image_line_heal_failed", line_id=str(line.id), secret_safe=True
                )
        for line_id in RetentionRepository.finalizable_line_ids():
            ImageLineRepository.finalize_captured(line_id)
        return requested

    @staticmethod
    def heal(line: CapturedImage) -> list[str]:
        """Request deletion of orphaned versions so a deleted line converges."""
        if RetentionRepository.has_line_deletion(line.id):
            return []
        requested: list[str] = []
        with RetentionRepository.lock_line(line.runner_id):
            reserved = ImageLineRepository.reserved_image_ids()
            for image in RetentionRepository.recoverable_versions(line.id):
                if str(image.id) in reserved:
                    continue
                try:
                    DeletionRepository.request(
                        DeletionTarget(line.organization_id, "image", image.id),
                        None,
                        mode="deferred",
                    )
                except (ConflictError, NotFoundError):
                    continue
                requested.append(str(image.id))
        return requested
