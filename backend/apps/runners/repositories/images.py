"""Image definitions, runner builds, image instances and their assignment."""

from __future__ import annotations

import uuid
from collections.abc import Iterable, Mapping
from dataclasses import asdict, dataclass, field

from django.db import IntegrityError, transaction
from django.db.models import Count, Max, Q, QuerySet
from django.db.models.functions import Length
from django.utils import timezone

from apps.runners.enums import TaskStatus
from apps.runners.models.images import (
    ImageBuildJob,
    ImageDefinition,
    ImageDeletionRequest,
    ImageInstance,
)
from apps.runners.models.inventory import InventoryResource
from apps.runners.models.runners import Runner
from apps.runners.models.workspaces import Task
from apps.runners.repositories.locking import lock_runner
from apps.runners.repositories.tenancy import serving_runners, visible_builds
from common.exceptions import ConflictError

#: Assignment states of a removal in progress or done; no build may start.
ASSIGNMENT_REMOVAL_STATES = ["pending_deletion", "deleting", "deleted", "delete_failed"]
#: Relations read with every runner image build.
BUILD_JOB_RELATIONS = (
    "runner",
    "image_definition",
    "build_task",
    "current_generation",
    "pending_generation",
)


def _serves_ready_version(job: ImageBuildJob) -> bool:
    """Whether the line's current version is ready to start workspaces."""
    current = job.current_generation
    return current is not None and current.status == "ready"


@dataclass(frozen=True)
class ImageDefinitionSeed:
    """One global image recipe of the catalog."""

    id: uuid.UUID
    name: str
    base_distro: str
    packages: list[str] = field(default_factory=list[str])
    custom_init_script: str = ""


class ImageInstanceRepository:
    """Data access for ImageInstance records."""

    @staticmethod
    def populate_disk_floor(image: ImageInstance) -> ImageInstance:
        """Recover a virtual disk bound from mapped complete inventory.

        The caller holds the runner/image locks. Physical allocation is not a
        virtual size: only known, managed resources associated by inventory's
        identity validation can supply this bound.
        """
        virtual = (
            InventoryResource.objects.filter(
                image=image,
                managed=True,
                runtime__complete=True,
                runtime__snapshot__complete=True,
                virtual_bytes__gt=0,
            )
            .exclude(state="unknown")
            .aggregate(virtual=Max("virtual_bytes"))["virtual"]
        )
        minimum = (virtual + (1 << 30) - 1) // (1 << 30) if virtual else 0
        if minimum > (image.min_disk_size_gb or 0):
            image.min_disk_size_gb = minimum
            image.save(update_fields=["min_disk_size_gb", "updated_at"])
        return image

    @staticmethod
    def get_by_id(image_id: uuid.UUID) -> ImageInstance | None:
        """Fetch an image instance by ID, including source and runner info."""
        return (
            ImageInstance.objects.filter(id=image_id)
            .select_related(
                "runner",
                "origin_workspace",
                "origin_workspace__runner",
                "created_by",
                "origin_definition",
                "build_job",
                "build_job__runner",
                "build_job__image_definition",
                "captured_image",
            )
            .first()
        )

    @staticmethod
    def get_by_build_job_id(
        build_job_id: uuid.UUID,
    ) -> ImageInstance | None:
        """Fetch a built image instance by its runner build relation."""
        return (
            ImageInstance.objects.filter(current_assignments__id=build_job_id)
            .select_related(
                "runner",
                "origin_workspace",
                "origin_workspace__runner",
                "created_by",
                "origin_definition",
                "build_job",
                "build_job__runner",
                "build_job__image_definition",
                "captured_image",
            )
            .first()
        )

    @staticmethod
    def mark_ready_from_retired(image_id: uuid.UUID) -> None:
        """Mark a retired image instance ready again without changing its ref."""
        ImageInstance.objects.filter(
            id=image_id,
            status=ImageInstance.Status.RETIRED,
        ).update(status=ImageInstance.Status.READY)

    @staticmethod
    def mark_deleted(image_id: uuid.UUID) -> None:
        """Mark an image instance as fully deleted."""
        ImageInstance.objects.filter(id=image_id).update(
            status=ImageInstance.Status.DELETED,
            deleting_task_id=None,
            deleted_at=timezone.now(),
            delete_confirmed_at=timezone.now(),
        )

    @staticmethod
    def mark_delete_failed(image_id: uuid.UUID, *, error: str = "") -> None:
        """Mark an image instance deletion as failed."""
        ImageInstance.objects.filter(id=image_id).update(
            status=ImageInstance.Status.DELETE_FAILED,
            delete_last_error=error,
        )


class ImageDefinitionRepository:
    """Data access for image definition records."""

    @staticmethod
    def create(**fields: object) -> ImageDefinition:
        """Create an image definition from model field values.

        Raises:
            ConflictError: Another image of the organization has the name.
        """
        definition = ImageDefinition(**fields)
        ImageDefinitionRepository._save(definition)
        return definition

    @staticmethod
    def _save(definition: ImageDefinition) -> None:
        """Save a definition; one that was deleted gives up its name for it."""
        name = definition.name
        try:
            with transaction.atomic():
                ImageDefinition.objects.filter(
                    organization_id=definition.organization_id,
                    name=name,
                    status=ImageDefinition.Status.DELETED,
                ).exclude(id=definition.id).update(
                    name=f"{name[:200]} (deleted {uuid.uuid4()})"
                )
                definition.save()
        except IntegrityError as exc:
            raise ConflictError(
                f"An image named '{name}' already exists", code="image_name_taken"
            ) from exc

    @staticmethod
    def has_versions(definition_id: uuid.UUID) -> bool:
        """Tell whether any image version was ever allocated for this definition."""
        return ImageInstance.objects.filter(origin_definition_id=definition_id).exists()

    @staticmethod
    def update_recipe(
        definition_id: uuid.UUID, values: Mapping[str, object]
    ) -> ImageDefinition:
        """Serialize edits with generation rendering/allocation; never auto-build.

        Raises:
            ConflictError: The image is being removed or its new name is taken.
        """
        with transaction.atomic():
            definition = ImageDefinition.objects.select_for_update().get(
                id=definition_id
            )
            if definition.status not in {"active", "deactivated"}:
                raise ConflictError("Image definition is being removed")
            for field, value in values.items():
                if value is not None:
                    setattr(definition, field, value)
            ImageDefinitionRepository._save(definition)
            return definition

    @staticmethod
    def copy_name(base_name: str | None, org_id: uuid.UUID) -> str:
        """Return the first free ``<name> (Copy[ n])`` in an organization."""
        base = ((base_name or "").strip() or "image")[:255]
        candidate = base
        index = 1
        taken = ImageDefinition.objects.filter(organization_id=org_id).exclude(
            status=ImageDefinition.Status.DELETED
        )
        while taken.filter(name=candidate).exists():
            suffix = " (Copy)" if index == 1 else f" (Copy {index})"
            candidate = base[: 255 - len(suffix)] + suffix
            index += 1
        return candidate

    @staticmethod
    def list_by_org(organization_id: uuid.UUID) -> QuerySet[ImageDefinition]:
        """List the global and organization recipes with build summaries."""
        return ImageDefinitionRepository.annotate_build_summaries(
            ImageDefinition.objects.filter(
                Q(organization__isnull=True) | Q(organization_id=organization_id)
            ).exclude(status=ImageDefinition.Status.DELETED)
        ).order_by("name", "-updated_at", "-created_at")

    @staticmethod
    def annotate_build_summaries(
        queryset: QuerySet[ImageDefinition],
    ) -> QuerySet[ImageDefinition]:
        """Attach per-runner build counts used by the org-settings summary."""
        return queryset.annotate(
            summary_active=Count(
                "runner_builds",
                filter=Q(runner_builds__status=ImageBuildJob.Status.ACTIVE),
            ),
            summary_building=Count(
                "runner_builds",
                filter=Q(
                    runner_builds__status__in=[
                        ImageBuildJob.Status.PENDING,
                        ImageBuildJob.Status.BUILDING,
                    ]
                ),
            ),
            summary_failed=Count(
                "runner_builds",
                filter=Q(runner_builds__status=ImageBuildJob.Status.FAILED),
            ),
            summary_inactive=Count(
                "runner_builds",
                filter=Q(runner_builds__status=ImageBuildJob.Status.DEACTIVATED),
            ),
            summary_removing=Count(
                "runner_builds",
                filter=Q(
                    runner_builds__status__in=[
                        ImageBuildJob.Status.PENDING_DELETION,
                        ImageBuildJob.Status.DELETING,
                    ]
                ),
            ),
        )

    @staticmethod
    def build_summary(definition: ImageDefinition) -> dict[str, int]:
        """Return runner-build counts for API/MCP list payloads."""
        if hasattr(definition, "summary_active"):
            return {
                "active": int(getattr(definition, "summary_active", 0) or 0),
                "building": int(getattr(definition, "summary_building", 0) or 0),
                "failed": int(getattr(definition, "summary_failed", 0) or 0),
                "inactive": int(getattr(definition, "summary_inactive", 0) or 0),
                "removing": int(getattr(definition, "summary_removing", 0) or 0),
            }

        statuses = (
            ImageBuildJob.objects.filter(
                image_definition_id=definition.id,
            )
            .exclude(
                status=ImageBuildJob.Status.DELETED,
            )
            .values_list("status", flat=True)
        )
        counts = {
            "active": 0,
            "building": 0,
            "failed": 0,
            "inactive": 0,
            "removing": 0,
        }
        for status in statuses:
            if status == ImageBuildJob.Status.ACTIVE:
                counts["active"] += 1
            elif status in {
                ImageBuildJob.Status.PENDING,
                ImageBuildJob.Status.BUILDING,
            }:
                counts["building"] += 1
            elif status == ImageBuildJob.Status.FAILED:
                counts["failed"] += 1
            elif status == ImageBuildJob.Status.DEACTIVATED:
                counts["inactive"] += 1
            elif status in {
                ImageBuildJob.Status.PENDING_DELETION,
                ImageBuildJob.Status.DELETING,
            }:
                counts["removing"] += 1
        return counts

    @staticmethod
    def get_by_id(image_definition_id: uuid.UUID) -> ImageDefinition | None:
        """Fetch an image definition by primary key."""
        return ImageDefinition.objects.filter(id=image_definition_id).first()

    @staticmethod
    def get_by_id_and_org(
        image_definition_id: uuid.UUID,
        organization_id: uuid.UUID,
    ) -> ImageDefinition | None:
        """Fetch a visible image definition scoped to an organization."""
        return (
            ImageDefinition.objects.filter(
                id=image_definition_id,
            )
            .filter(Q(organization__isnull=True) | Q(organization_id=organization_id))
            .first()
        )

    @staticmethod
    def activate(definition_id: uuid.UUID) -> None:
        """Re-activate only when no durable deletion request still owns retirement."""
        if (
            ImageDeletionRequest.objects.filter(
                target_type="definition", target_id=definition_id
            )
            .exclude(phase__in=["completed", "cancelled"])
            .exists()
        ):
            raise ConflictError(
                "Cancel or resolve deletion before restoring definition"
            )
        ImageDefinition.objects.filter(id=definition_id).update(
            status=ImageDefinition.Status.ACTIVE,
            deactivated_at=None,
            delete_last_error="",
        )

    @staticmethod
    def mark_delete_failed(definition_id: uuid.UUID, *, error: str = "") -> None:
        """Mark definition deletion as failed."""
        ImageDefinition.objects.filter(id=definition_id).update(
            status=ImageDefinition.Status.DELETE_FAILED,
            delete_last_error=error,
        )


class ImageBuildJobRepository:
    """Data access for runner image build records."""

    @staticmethod
    def activate(job_id: uuid.UUID) -> ImageBuildJob:
        """Make an assignment selectable again unless it is being removed."""
        job = ImageBuildJob.objects.get(pk=job_id)
        if job.status in ASSIGNMENT_REMOVAL_STATES:
            raise ConflictError("Image assignment is being removed")
        ImageBuildJob.objects.filter(id=job_id).update(
            status="active", deactivated_at=None
        )
        return ImageBuildJobRepository.require(job_id)

    @staticmethod
    def ensure_inactive(definition: ImageDefinition, runner: Runner) -> ImageBuildJob:
        """Create or deactivate an assignment without requesting a build."""
        with transaction.atomic():
            lock_runner(runner.id)
            job, _ = ImageBuildJob.objects.get_or_create(
                image_definition=definition, runner=runner
            )
            job = ImageBuildJob.objects.select_for_update().get(pk=job.id)
            if job.status in ASSIGNMENT_REMOVAL_STATES:
                raise ConflictError("Image assignment is being removed")
            job.status = "deactivated"
            job.save(update_fields=["status", "updated_at"])
            return job

    @staticmethod
    def list_for_definition(
        image_definition_id: uuid.UUID,
        organization_id: uuid.UUID | None = None,
    ) -> QuerySet[ImageBuildJob]:
        """List runner image builds, optionally scoped to an organization.

        The ``build_log`` column is deferred: list/poll responses carry
        status + metadata only (see ``ImageBuildJobListOut``). The full log
        is served on demand via the dedicated ``/log/`` endpoint. This keeps
        the 3s frontend polling from re-reading megabytes of log text.
        """
        queryset = ImageBuildJob.objects.filter(
            image_definition_id=image_definition_id
        ).exclude(status=ImageBuildJob.Status.DELETED)
        if organization_id is not None:
            queryset = queryset.filter(
                serving_runners(organization_id, via="runner__"),
                visible_builds(organization_id),
            )
        return (
            queryset.select_related(
                "runner",
                "image_definition",
                "build_task",
                "current_generation",
                "pending_generation",
            )
            .defer("build_log")
            .annotate(build_log_size=Length("build_log"))
        )

    @staticmethod
    def get(
        image_definition_id: uuid.UUID,
        runner_id: uuid.UUID,
        organization_id: uuid.UUID | None = None,
    ) -> ImageBuildJob | None:
        """Fetch one runner image build, optionally scoped to an organization."""
        queryset = ImageBuildJob.objects.filter(
            image_definition_id=image_definition_id,
            runner_id=runner_id,
        )
        if organization_id is not None:
            queryset = queryset.filter(
                serving_runners(organization_id, via="runner__"),
                visible_builds(organization_id),
            )
        return queryset.select_related(*BUILD_JOB_RELATIONS).first()

    @staticmethod
    def get_by_id(build_job_id: uuid.UUID) -> ImageBuildJob | None:
        """Fetch one runner image build by primary key."""
        return (
            ImageBuildJob.objects.filter(id=build_job_id)
            .select_related(*BUILD_JOB_RELATIONS)
            .first()
        )

    @staticmethod
    def require(build_job_id: uuid.UUID) -> ImageBuildJob:
        """Fetch one runner image build that must exist, with its relations."""
        return ImageBuildJob.objects.select_related(*BUILD_JOB_RELATIONS).get(
            id=build_job_id
        )

    @staticmethod
    def get_for_org(
        image_definition_id: uuid.UUID,
        runner_id: uuid.UUID,
        organization_id: uuid.UUID,
    ) -> ImageBuildJob | None:
        """Fetch one runner image build scoped to an organization."""
        return ImageBuildJobRepository.get(
            image_definition_id,
            runner_id,
            organization_id=organization_id,
        )

    @staticmethod
    def mark_delete_failed(build_job_id: uuid.UUID, *, error: str = "") -> None:
        """Mark build job deletion as failed."""
        ImageBuildJob.objects.filter(id=build_job_id).update(
            status=ImageBuildJob.Status.DELETE_FAILED,
            delete_last_error=error,
        )

    @staticmethod
    def has_in_progress_deletes_for_definition(
        definition_id: uuid.UUID,
    ) -> bool:
        """Return whether any child job still awaits runner-side deletion."""
        return ImageBuildJob.objects.filter(
            image_definition_id=definition_id,
            status__in=[
                ImageBuildJob.Status.PENDING_DELETION,
                ImageBuildJob.Status.DELETING,
            ],
        ).exists()


class ImageAssignmentRepository:
    """Project the latest requested generation under runner/assignment locks."""

    @staticmethod
    def reconcile(job: ImageBuildJob) -> None:
        """Reconcile terminal execution, retaining current images and delete intents.

        Retirement may defer promotion beyond task completion. The durable
        build_task correlation selects the result, independent of older builds.
        """
        image = (
            (
                ImageInstance.objects.select_for_update()
                .filter(build_job=job, creating_task_id=job.build_task_id)
                .first()
            )
            if job.build_task_id
            else None
        )
        if image is None:
            return
        task = Task.objects.select_for_update().get(pk=job.build_task_id)
        if task.status not in {TaskStatus.COMPLETED, TaskStatus.FAILED}:
            return
        if job.pending_generation_id == image.id:
            job.pending_generation = None
        if job.status not in ASSIGNMENT_REMOVAL_STATES:
            if task.status == TaskStatus.COMPLETED.value and image.status == "ready":
                job.current_generation = image
                job.built_at = task.completed_at
                if job.status != "deactivated":
                    job.status = "active"
            elif (
                task.status == TaskStatus.FAILED.value
                and image.status == "failed"
                and not _serves_ready_version(job)
                and job.status != "deactivated"
            ):
                job.status = "failed"
        job.save()


class ImageCatalogRepository:
    """Create catalog recipes without touching rows staff already edited."""

    @staticmethod
    def create_missing(seeds: Iterable[ImageDefinitionSeed], *, using: str) -> None:
        """Create global recipes whose id and global name are both unused."""
        definitions = ImageDefinition.objects.using(using)
        with transaction.atomic(using=using):
            for seed in seeds:
                global_name = definitions.filter(
                    name=seed.name, organization__isnull=True
                )
                if definitions.filter(id=seed.id).exists() or global_name.exists():
                    continue
                definitions.create(organization=None, **asdict(seed))
