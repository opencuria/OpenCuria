"""Image lines: one version model for captured images and definition builds.

Reads leave out ``build_log`` (up to 200,000 characters per build): workspace and
image lists ask for lines on every load.
"""

from __future__ import annotations

import uuid
from collections.abc import Generator, Iterable
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Literal

from django.db import transaction
from django.db.models import (
    OuterRef,
    Prefetch,
    Q,
    QuerySet,
    Subquery,
    prefetch_related_objects,
)

from apps.organizations.models import Organization
from apps.runners.models.images import (
    CapturedImage,
    ImageBuildJob,
    ImageDeletionRequest,
    ImageInstance,
)
from apps.runners.models.workspaces import Workspace
from apps.runners.repositories.locking import lock_runner

PIN_TERMINAL_STATUSES = ["deleted", "removed"]


DONE_DELETION_PHASES = ["completed", "cancelled"]


ACTIVE_JOB_STATUSES = {"active"}


#: A version line is a captured image or a definition build.
ImageLineKind = Literal["captured", "definition"]


@dataclass(frozen=True)
class ImageLine:
    """Identity of a version line; ``kind`` is ``captured`` or ``definition``."""

    kind: ImageLineKind
    id: uuid.UUID
    name: str
    runner_id: uuid.UUID

    @property
    def filter(self) -> Q:
        """Version filter for this line."""
        if self.kind == "captured":
            return Q(captured_image_id=self.id)
        return Q(build_job_id=self.id)


class ImageLineRepository:
    """Read lines, selected versions, pins and reservations for both line kinds."""

    @staticmethod
    def lines_for_images(
        images: list[ImageInstance],
    ) -> dict[uuid.UUID, ImageLine]:
        """Resolve version line identities without a query for each image."""
        prefetch_related_objects(
            images,
            "captured_image",
            Prefetch("build_job", ImageBuildJob.objects.defer("build_log")),
            "build_job__image_definition",
        )
        return {image.id: ImageLineRepository.line_of(image) for image in images}

    @staticmethod
    def line_of(image: ImageInstance) -> ImageLine:
        """Return the captured or definition line a version belongs to."""
        line = image.captured_image
        if line is not None:
            return ImageLine("captured", line.id, line.name, line.runner_id)
        job = image.build_job
        if job is None:
            raise ValueError(f"Image version {image.id} belongs to no image line")
        return ImageLine("definition", job.id, job.image_definition.name, job.runner_id)

    @staticmethod
    def captured(line_id: uuid.UUID) -> ImageLine | None:
        """Return a captured line by id."""
        line = CapturedImage.objects.filter(pk=line_id).first()
        if line is None:
            return None
        return ImageLine("captured", line.id, line.name, line.runner_id)

    @staticmethod
    def latest(line: ImageLine | None) -> ImageInstance | None:
        """Return the version new workspaces and updates use; None if unavailable."""
        if line is None:
            return None
        return ImageLineRepository.latest_many([line])[line]

    @staticmethod
    def latest_many(
        lines: list[ImageLine],
    ) -> dict[ImageLine, ImageInstance | None]:
        """Resolve selected versions in at most one query per line kind."""
        selected_by_key: dict[tuple[str, uuid.UUID], ImageInstance | None] = {}
        captured = {line.id for line in lines if line.kind == "captured"}
        definitions = {line.id for line in lines if line.kind == "definition"}
        if captured:
            latest_id = (
                ImageInstance.objects.filter(
                    captured_image_id=OuterRef("pk"), status="ready"
                )
                .exclude(runner_ref="")
                .order_by("-generation")
                .values("id")[:1]
            )
            selected = (
                CapturedImage.objects.filter(pk__in=captured, status="active")
                .order_by()
                .annotate(latest_id=Subquery(latest_id))
                .values("latest_id")
            )
            for image in ImageInstance.objects.filter(pk__in=Subquery(selected)):
                if image.captured_image_id is not None:
                    selected_by_key[("captured", image.captured_image_id)] = image
        if definitions:
            jobs = (
                ImageBuildJob.objects.filter(
                    pk__in=definitions,
                    status__in=ACTIVE_JOB_STATUSES,
                    image_definition__status="active",
                    current_generation__status="ready",
                )
                .select_related("current_generation")
                .defer("build_log")
            )
            for job in jobs:
                selected_by_key[("definition", job.id)] = job.current_generation
        return {line: selected_by_key.get((line.kind, line.id)) for line in lines}

    @staticmethod
    def latest_for(image: ImageInstance) -> ImageInstance | None:
        """Latest version of the line an image belongs to."""
        return ImageLineRepository.latest(ImageLineRepository.line_of(image))

    @staticmethod
    def pinning_workspaces(image_ids: Iterable[uuid.UUID]) -> QuerySet[Workspace]:
        """Workspaces based on (or being recreated onto) any of the images."""
        ids = list(image_ids)
        return Workspace.objects.filter(
            Q(base_image_instance_id__in=ids)
            | Q(pending_base_image_instance_id__in=ids)
        ).exclude(status__in=PIN_TERMINAL_STATUSES)

    @staticmethod
    def pin_counts(image_ids: Iterable[uuid.UUID]) -> dict[uuid.UUID, int]:
        """Count the distinct pinning workspaces per image id.

        Only counts leave this repository: workspace names are private to
        their owners and never part of image usage.
        """
        ids = set(image_ids)
        counts: dict[uuid.UUID, int] = {}
        pins = ImageLineRepository.pinning_workspaces(ids).values_list(
            "base_image_instance_id", "pending_base_image_instance_id"
        )
        for base_id, pending_id in pins:
            for image_id in {base_id, pending_id} & ids:
                counts[image_id] = counts.get(image_id, 0) + 1
        return counts

    @staticmethod
    def ready_ids(line: ImageLine, limit: int) -> list[uuid.UUID]:
        """Read up to ``limit`` ready version ids, newest first."""
        return list(
            ImageInstance.objects.filter(line.filter, status="ready")
            .order_by("-generation")
            .values_list("id", flat=True)[:limit]
        )

    @staticmethod
    def _version_filter(lines: list[ImageLine]) -> Q:
        """Match versions of the requested captured and definition lines."""
        return Q(
            captured_image_id__in=[line.id for line in lines if line.kind == "captured"]
        ) | Q(build_job_id__in=[line.id for line in lines if line.kind == "definition"])

    @staticmethod
    def ready_ids_many(
        lines: list[ImageLine],
    ) -> dict[tuple[str, uuid.UUID], list[uuid.UUID]]:
        """Read ready ids grouped by line identity with one ordered query."""
        ready: dict[tuple[str, uuid.UUID], list[uuid.UUID]] = {
            (line.kind, line.id): [] for line in lines
        }
        rows = (
            ImageInstance.objects.filter(
                ImageLineRepository._version_filter(lines), status="ready"
            )
            .order_by("-generation")
            .values_list("id", "captured_image_id", "build_job_id")
        )
        for image_id, captured_id, build_id in rows:
            key = ("captured", captured_id) if captured_id else ("definition", build_id)
            ready[key].append(image_id)
        return ready

    @staticmethod
    def ready_versions_excluding(
        line: ImageLine, excluded_ids: set[uuid.UUID]
    ) -> list[ImageInstance]:
        """Read ready versions other than the supplied ids."""
        return list(
            ImageInstance.objects.filter(line.filter, status="ready").exclude(
                pk__in=excluded_ids
            )
        )

    @staticmethod
    def reserved_image_ids(
        exclude_target: tuple[str, uuid.UUID] | None = None,
    ) -> set[str]:
        """Image ids already owned by a live deletion request."""
        reserved: set[str] = set()
        requests = ImageDeletionRequest.objects.exclude(phase__in=DONE_DELETION_PHASES)
        if exclude_target is not None:
            requests = requests.exclude(
                target_type=exclude_target[0], target_id=exclude_target[1]
            )
        for request in requests:
            reserved |= {
                key.split(":", 1)[1]
                for key in request.previous
                if key.startswith("image:")
            }
        return reserved

    @staticmethod
    def captured_lines(
        org_id: uuid.UUID, created_by_id: int
    ) -> QuerySet[CapturedImage]:
        """Return a user's visible captured images in an organization."""
        return (
            CapturedImage.objects.filter(
                organization_id=org_id, created_by_id=created_by_id
            )
            .exclude(status="deleted")
            .select_related("runner")
        )

    @staticmethod
    def captured_line(line_id: uuid.UUID, org_id: uuid.UUID) -> CapturedImage | None:
        """One captured image of an organization."""
        return (
            CapturedImage.objects.filter(pk=line_id, organization_id=org_id)
            .select_related("runner")
            .first()
        )

    @staticmethod
    def rename_captured(line_id: uuid.UUID, name: str) -> None:
        """Rename a line; version rows keep their immutable publication name."""
        CapturedImage.objects.filter(pk=line_id).update(name=name)

    @staticmethod
    def version_rows(line: ImageLine) -> list[ImageInstance]:
        """Versions with the relations needed for presentation."""
        return ImageLineRepository.version_rows_for_lines([line])

    @staticmethod
    def version_rows_for_lines(lines: list[ImageLine]) -> list[ImageInstance]:
        """Load non-deleted versions and presentation relations in one query."""
        return list(
            ImageInstance.objects.filter(ImageLineRepository._version_filter(lines))
            .exclude(status="deleted")
            .order_by("-generation", "-created_at")
            .select_related(
                "runner",
                "captured_image",
                "build_job__runner",
                "build_job__image_definition",
            )
            .defer("build_job__build_log")
        )

    @staticmethod
    def finalize_captured(line_id: uuid.UUID) -> bool:
        """Delete a line without remaining versions; return whether it was."""
        if (
            ImageInstance.objects.filter(captured_image_id=line_id)
            .exclude(status="deleted")
            .exists()
        ):
            return False
        return bool(
            CapturedImage.objects.filter(pk=line_id)
            .exclude(status="deleted")
            .update(status="deleted")
        )

    @staticmethod
    def next_captured_version(line_id: uuid.UUID) -> int:
        """Monotonic version number; numbers of failed versions are never reused."""
        current = (
            ImageInstance.objects.filter(captured_image_id=line_id)
            .order_by("-generation")
            .values_list("generation", flat=True)
            .first()
        )
        return (current or 0) + 1


INACTIVE_JOB_STATUSES = ["pending_deletion", "deleting", "deleted", "delete_failed"]


class RetentionRepository:
    """Read retention inputs; workflow and deletion decisions live in the service."""

    @staticmethod
    def lines() -> list[tuple[ImageLine, uuid.UUID | None]]:
        """All live lines with their owner (``None``: the instance's lines)."""
        captured = [
            (
                ImageLine("captured", line.id, line.name, line.runner_id),
                line.organization_id,
            )
            for line in CapturedImage.objects.filter(status="active").only(
                "id", "name", "runner_id", "organization_id"
            )
        ]
        built = [
            (
                ImageLine(
                    "definition", job.id, job.image_definition.name, job.runner_id
                ),
                job.owner_organization_id,
            )
            for job in ImageBuildJob.objects.exclude(status__in=INACTIVE_JOB_STATUSES)
            .select_related("runner", "image_definition")
            .only(
                "id",
                "runner_id",
                "runner__organization_id",
                "image_definition__name",
                "image_definition__organization_id",
            )
        ]
        return [*captured, *built]

    @staticmethod
    def owner_of(line: ImageLine) -> uuid.UUID | None:
        """Return the owner of a line; ``None``: the instance (or a missing line)."""
        if line.kind == "captured":
            return (
                CapturedImage.objects.filter(pk=line.id)
                .values_list("organization_id", flat=True)
                .first()
            )
        job = (
            ImageBuildJob.objects.select_related("runner", "image_definition")
            .filter(pk=line.id)
            .first()
        )
        return job.owner_organization_id if job is not None else None

    @staticmethod
    def configured_keep(org_id: uuid.UUID) -> int | None:
        """Read the stored retention setting without applying policy defaults."""
        return (
            Organization.objects.filter(pk=org_id)
            .values_list("image_versions_to_keep", flat=True)
            .first()
        )

    @staticmethod
    @contextmanager
    def lock_line(runner_id: uuid.UUID) -> Generator[None, None, None]:
        """Keep selection and retirement atomic with capture and workspace pins."""
        with transaction.atomic():
            lock_runner(runner_id)
            yield

    @staticmethod
    def pending_lines() -> list[CapturedImage]:
        """Load captured lines pending deletion for orphan recovery."""
        return list(CapturedImage.objects.filter(status="pending_deletion"))

    @staticmethod
    def finalizable_line_ids() -> list[uuid.UUID]:
        """Read line ids whose remaining versions may have disappeared."""
        return list(
            CapturedImage.objects.filter(
                status__in=["active", "pending_deletion"]
            ).values_list("id", flat=True)
        )

    @staticmethod
    def has_line_deletion(line_id: uuid.UUID) -> bool:
        """Read whether a live request already owns deletion of the whole line."""
        return (
            ImageDeletionRequest.objects.filter(
                target_type="captured_image", target_id=line_id
            )
            .exclude(phase__in=DONE_DELETION_PHASES)
            .exists()
        )

    @staticmethod
    def recoverable_versions(line_id: uuid.UUID) -> list[ImageInstance]:
        """Load versions outside deleted, deleting and in-flight capture states."""
        return list(
            ImageInstance.objects.filter(captured_image_id=line_id).exclude(
                status__in=["deleted", "deleting", "capturing"]
            )
        )
