"""Image definitions, runner builds, captured images, image instances and deletions."""

from __future__ import annotations

import uuid
from collections.abc import Iterable
from datetime import datetime
from typing import TYPE_CHECKING

from django.conf import settings
from django.db import models
from typing_extensions import override

from apps.runners.domain.deletion import DeletionGraph
from common.exceptions import ConflictError
from common.guest_os import LINUX, WINDOWS
from common.models import creation_timestamp, update_timestamp, uuid_primary_key

from .fields import (
    JsonObject,
    blank_text,
    counter,
    diagnostic_text,
    optional_timestamp,
    task_link,
)
from .runners import Runner

if TYPE_CHECKING:
    from django.db.models.base import ModelBase
    from django.db.models.fields.related_descriptors import RelatedManager

    from apps.accounts.models import User
    from apps.organizations.models import Organization

GUEST_OS_CHOICES = ((LINUX, "Linux"), (WINDOWS, "Windows"))


class WriteOnceRecord(models.Model):
    """A row whose updates are checked against its write-once data."""

    class Meta:
        abstract = True

    @override
    def save(
        self,
        *,
        force_insert: bool | tuple[ModelBase, ...] = False,
        force_update: bool = False,
        using: str | None = None,
        update_fields: Iterable[str] | None = None,
    ) -> None:
        """Check an update of a stored row, then save it."""
        if not self._state.adding:
            self.check_update()
        super().save(
            force_insert=force_insert,
            force_update=force_update,
            using=using,
            update_fields=update_fields,
        )

    def check_update(self) -> None:
        """Raise ``ValueError`` when saving would change write-once data."""


class ImageDefinition(models.Model):
    """DB-managed definition of a buildable workspace image."""

    class Status(models.TextChoices):
        ACTIVE = "active", "Active"
        DEACTIVATED = "deactivated", "Deactivated"
        PENDING_DELETION = "pending_deletion", "Pending Deletion"
        DELETING = "deleting", "Deleting"
        DELETED = "deleted", "Deleted"
        DELETE_FAILED = "delete_failed", "Delete Failed"

    id = uuid_primary_key()
    organization: models.ForeignKey[Organization | None] = models.ForeignKey(
        "organizations.Organization",
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="image_definitions",
        help_text=(
            "The organization that owns this image definition. "
            "Null means this is a standard/global definition."
        ),
    )
    organization_id: uuid.UUID | None
    created_by: models.ForeignKey[User | None] = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="created_image_definitions",
    )
    created_by_id: int | None
    name: models.CharField[str, str] = models.CharField(max_length=255)
    description = blank_text()
    base_distro: models.CharField[str, str] = models.CharField(
        max_length=255, default="ubuntu:22.04"
    )
    packages: models.JSONField[list[str], list[str]] = models.JSONField(
        default=list, blank=True
    )
    env_vars: models.JSONField[dict[str, str], dict[str, str]] = models.JSONField(
        default=dict, blank=True
    )
    custom_init_script = blank_text()
    status: models.CharField[str, str] = models.CharField(
        max_length=20,
        choices=Status.choices,
        default=Status.ACTIVE,
        help_text="Lifecycle status of the image definition.",
    )
    deactivated_at = optional_timestamp()
    delete_requested_at = optional_timestamp()
    delete_started_at = optional_timestamp()
    delete_confirmed_at = optional_timestamp()
    delete_last_error = blank_text()
    delete_attempt_count = counter()
    deleted_at = optional_timestamp()
    created_at = creation_timestamp()
    updated_at = update_timestamp()

    class Meta:
        db_table = "runners_image_definition"
        ordering = ["name", "-updated_at", "-created_at"]
        constraints = [
            models.UniqueConstraint(
                fields=["name"],
                condition=models.Q(organization__isnull=True),
                name="unique_standard_image_definition_name",
            ),
            models.UniqueConstraint(
                fields=["name", "organization"],
                condition=models.Q(organization__isnull=False),
                name="unique_org_image_definition_name",
            ),
        ]

    def __str__(self) -> str:
        if self.organization_id:
            return f"ImageDefinition({self.name}, org={self.organization_id})"
        return f"ImageDefinition({self.name})"

    @property
    def is_active(self) -> bool:
        """Whether the definition accepts new workspaces (derived from ``status``)."""
        return self.status == self.Status.ACTIVE.value

    @is_active.setter
    def is_active(self, value: bool) -> None:
        if self.status not in {self.Status.ACTIVE, self.Status.DEACTIVATED}:
            raise ConflictError("Image definition is being removed")
        self.status = self.Status.ACTIVE if value else self.Status.DEACTIVATED


class ImageRevision(WriteOnceRecord):
    """Immutable recipe snapshot, including the exact input sent to the runner."""

    id = uuid_primary_key()
    definition: models.ForeignKey[ImageDefinition] = models.ForeignKey(
        ImageDefinition, on_delete=models.PROTECT, related_name="revisions"
    )
    definition_id: uuid.UUID
    digest: models.CharField[str, str] = models.CharField(max_length=64)
    recipe: models.JSONField[JsonObject, JsonObject] = models.JSONField()
    rendered_input: models.JSONField[JsonObject | None, JsonObject | None] = (
        models.JSONField(null=True, blank=True)
    )
    created_at = creation_timestamp()

    class Meta(WriteOnceRecord.Meta):
        constraints = [
            models.UniqueConstraint(
                fields=["definition", "digest"], name="unique_image_revision_digest"
            )
        ]

    def __str__(self) -> str:
        return f"ImageRevision({self.definition_id}, digest={self.digest[:12]})"

    @override
    def check_update(self) -> None:
        """Refuse every update: a revision is the exact input a build used."""
        raise ValueError("Image revisions are immutable")


class ImageBuildJob(models.Model):
    """Per-runner build/activation status for an image definition."""

    class Status(models.TextChoices):
        PENDING = "pending", "Pending"
        BUILDING = "building", "Building"
        ACTIVE = "active", "Active"
        FAILED = "failed", "Failed"
        DEACTIVATED = "deactivated", "Deactivated"
        PENDING_DELETION = "pending_deletion", "Pending Deletion"
        DELETING = "deleting", "Deleting"
        DELETED = "deleted", "Deleted"
        DELETE_FAILED = "delete_failed", "Delete Failed"

    id = uuid_primary_key()
    image_definition: models.ForeignKey[ImageDefinition] = models.ForeignKey(
        ImageDefinition,
        on_delete=models.CASCADE,
        related_name="runner_builds",
    )
    image_definition_id: uuid.UUID
    runner: models.ForeignKey[Runner] = models.ForeignKey(
        Runner,
        on_delete=models.CASCADE,
        related_name="image_builds",
    )
    runner_id: uuid.UUID
    current_generation: models.ForeignKey[ImageInstance | None] = models.ForeignKey(
        "ImageInstance",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="current_assignments",
    )
    current_generation_id: uuid.UUID | None
    pending_generation: models.ForeignKey[ImageInstance | None] = models.ForeignKey(
        "ImageInstance",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="pending_assignments",
    )
    pending_generation_id: uuid.UUID | None

    status: models.CharField[str, str] = models.CharField(
        max_length=20,
        choices=Status.choices,
        default=Status.PENDING,
    )
    build_log = blank_text()
    #: Read by id only; workspaces depend on images, never the reverse.
    build_task: models.ForeignKey[models.Model | None] = models.ForeignKey(
        "runners.Task",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="build_jobs",
    )
    build_task_id: uuid.UUID | None
    deleting_task = task_link("deleting_task_id")
    deleting_task_id: uuid.UUID | None
    delete_requested_at = optional_timestamp()
    delete_started_at = optional_timestamp()
    delete_confirmed_at = optional_timestamp()
    delete_last_error = blank_text()
    delete_attempt_count = counter()
    built_at = optional_timestamp()
    deactivated_at = optional_timestamp()
    created_at = creation_timestamp()
    updated_at = update_timestamp()
    generations: RelatedManager[ImageInstance]

    class Meta:
        db_table = "runners_build_job"
        ordering = ["-updated_at", "-created_at"]
        constraints = [
            models.UniqueConstraint(
                fields=["image_definition", "runner"],
                name="uniq_build_job_definition_runner",
            )
        ]

    def __str__(self) -> str:
        return (
            "ImageBuildJob("
            f"definition={self.image_definition_id}, runner={self.runner_id}, "
            f"status={self.status})"
        )

    @property
    def owner_organization_id(self) -> uuid.UUID | None:
        """The organization owning this build; ``None``: the instance owns it.

        A recipe's organization owns its builds. A global recipe's build
        belongs to its runner's organization, or to the instance on an
        instance runner.
        """
        owner = self.image_definition.organization_id
        return owner if owner is not None else self.runner.organization_id


class CapturedImage(models.Model):
    """A versioned line of workspace captures owned by one user on one runner."""

    class Status(models.TextChoices):
        ACTIVE = "active", "Active"
        PENDING_DELETION = "pending_deletion", "Pending Deletion"
        DELETED = "deleted", "Deleted"

    id = uuid_primary_key()
    organization: models.ForeignKey[Organization] = models.ForeignKey(
        "organizations.Organization",
        on_delete=models.CASCADE,
        related_name="captured_images",
    )
    organization_id: uuid.UUID
    runner: models.ForeignKey[Runner] = models.ForeignKey(
        Runner,
        on_delete=models.CASCADE,
        related_name="captured_images",
    )
    runner_id: uuid.UUID
    created_by: models.ForeignKey[User | None] = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="captured_images",
    )
    created_by_id: int | None
    name: models.CharField[str, str] = models.CharField(max_length=255)
    status: models.CharField[str, str] = models.CharField(
        max_length=20,
        choices=Status.choices,
        default=Status.ACTIVE,
    )
    created_at = creation_timestamp()
    updated_at = update_timestamp()

    class Meta:
        db_table = "runners_captured_image"
        ordering = ["name", "-created_at"]

    def __str__(self) -> str:
        return f"CapturedImage({self.name}, status={self.status})"


#: Columns that identify an image version; they never change after creation.
IMAGE_IDENTITY_FIELDS = (
    "runner_id",
    "origin_type",
    "origin_definition_id",
    "build_job_id",
    "captured_image_id",
    "revision_id",
    "generation",
    "guest_os",
)


class ImageInstance(WriteOnceRecord):
    """Concrete runnable image instance tracked independently from definitions."""

    class OriginType(models.TextChoices):
        DEFINITION_BUILD = "definition_build", "Definition Build"
        WORKSPACE_CAPTURE = "workspace_capture", "Workspace Capture"

    class Status(models.TextChoices):
        BUILDING = "building", "Building"
        CAPTURING = "capturing", "Capturing"
        READY = "ready", "Ready"
        RETIRED = "retired", "Retired"
        PENDING_DELETION = "pending_deletion", "Pending Deletion"
        DELETING = "deleting", "Deleting"
        DELETED = "deleted", "Deleted"
        DELETE_FAILED = "delete_failed", "Delete Failed"
        FAILED = "failed", "Failed"

    id = uuid_primary_key()
    runner: models.ForeignKey[Runner] = models.ForeignKey(
        Runner,
        on_delete=models.CASCADE,
        related_name="image_instances",
    )
    runner_id: uuid.UUID
    origin_type: models.CharField[str, str] = models.CharField(
        max_length=32,
        choices=OriginType.choices,
        default=OriginType.WORKSPACE_CAPTURE,
    )
    origin_definition: models.ForeignKey[ImageDefinition | None] = models.ForeignKey(
        ImageDefinition,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="image_instances",
    )
    origin_definition_id: uuid.UUID | None
    #: Provenance; typed as a plain model so images never import workspaces.
    origin_workspace: models.ForeignKey[models.Model | None] = models.ForeignKey(
        "runners.Workspace",
        on_delete=models.SET_NULL,
        related_name="captured_image_instances",
        null=True,
        blank=True,
    )
    origin_workspace_id: uuid.UUID | None
    build_job: models.ForeignKey[ImageBuildJob | None] = models.ForeignKey(
        ImageBuildJob,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="generations",
    )
    build_job_id: uuid.UUID | None
    created_by: models.ForeignKey[User | None] = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        related_name="image_instances",
        null=True,
        blank=True,
        help_text="The user who created this image instance.",
    )
    created_by_id: int | None
    revision: models.ForeignKey[ImageRevision | None] = models.ForeignKey(
        ImageRevision,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="generations",
    )
    revision_id: uuid.UUID | None
    captured_image: models.ForeignKey[CapturedImage | None] = models.ForeignKey(
        CapturedImage,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="versions",
    )
    captured_image_id: uuid.UUID | None
    generation: models.PositiveIntegerField[int | None, int | None] = (
        models.PositiveIntegerField(
            null=True,
            blank=True,
            help_text="Version number within the image line (build job or capture).",
        )
    )
    message: models.TextField[str, str] = models.TextField(
        blank=True,
        default="",
        db_default="",
        help_text="Short description of what changed in this version.",
    )
    process_definitions: models.JSONField[
        list[dict[str, str]], list[dict[str, str]]
    ] = models.JSONField(
        default=list,
        blank=True,
        help_text=(
            "Persistent process definitions captured with this version "
            "(name, command, workdir); restored without starting them."
        ),
    )
    min_disk_size_gb: models.PositiveIntegerField[int | None, int | None] = (
        models.PositiveIntegerField(
            null=True,
            blank=True,
            help_text="Smallest workspace disk (GiB) that can hold this captured version.",
        )
    )
    guest_os: models.CharField[str, str] = models.CharField(
        max_length=16,
        choices=GUEST_OS_CHOICES,
        default=LINUX,
        db_default=LINUX,
        help_text="Operating system of the guest; fixed when the version is created.",
    )

    runner_ref: models.CharField[str, str] = models.CharField(
        max_length=512,
        blank=True,
        default="",
        help_text=("QCOW2 image reference on the runner."),
    )
    name: models.CharField[str, str] = models.CharField(
        max_length=255,
        help_text="Human-readable image instance name.",
    )
    size_bytes: models.BigIntegerField[int | None, int | None] = models.BigIntegerField(
        null=True,
        blank=True,
        default=None,
        help_text="Image instance size in bytes.",
    )
    status: models.CharField[str, str] = models.CharField(
        max_length=20,
        choices=Status.choices,
        default=Status.READY,
        help_text="Lifecycle status of the image instance.",
    )
    creating_task = task_link("creating_task_id")
    creating_task_id: uuid.UUID | None
    deleting_task = task_link("deleting_task_id")
    deleting_task_id: uuid.UUID | None
    delete_requested_at = optional_timestamp(
        help_text="When deletion was first requested."
    )
    delete_started_at = optional_timestamp(
        help_text="When the runner began physical deletion."
    )
    delete_confirmed_at = optional_timestamp(
        help_text="When the runner confirmed deletion."
    )
    delete_last_error = blank_text(
        help_text="Last error message from a deletion attempt."
    )
    delete_attempt_count = counter(help_text="Number of deletion attempts.")
    deleted_at = optional_timestamp()
    created_at = creation_timestamp()
    updated_at = update_timestamp()

    class Meta(WriteOnceRecord.Meta):
        db_table = "runners_image_instance"
        ordering = ["-created_at"]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(size_bytes__isnull=True)
                | models.Q(size_bytes__gte=0),
                name="image_size_nonnegative",
            ),
            models.UniqueConstraint(
                fields=["build_job", "generation"], name="unique_image_generation"
            ),
            models.UniqueConstraint(
                fields=["captured_image", "generation"],
                name="unique_captured_image_version",
            ),
            models.CheckConstraint(
                condition=models.Q(
                    origin_type="definition_build",
                    origin_definition__isnull=False,
                    build_job__isnull=False,
                    revision__isnull=False,
                    generation__gte=1,
                    generation__isnull=False,
                    origin_workspace__isnull=True,
                    captured_image__isnull=True,
                )
                | models.Q(
                    origin_type="workspace_capture",
                    origin_definition__isnull=True,
                    build_job__isnull=True,
                    revision__isnull=True,
                    captured_image__isnull=False,
                    generation__gte=1,
                    generation__isnull=False,
                ),
                name="image_origin_valid",
            ),
        ]

    def __str__(self) -> str:
        return (
            "ImageInstance("
            f"{self.name}, origin_type={self.origin_type}, status={self.status})"
        )

    @property
    def owner_organization_id(self) -> uuid.UUID | None:
        """The organization owning this version; ``None``: the instance owns it.

        A capture belongs to the organization of its line, a build to the one
        of its recipe and a global recipe's build to the one of its runner,
        which is no organization on an instance runner.
        """
        if self.captured_image_id is not None and self.captured_image is not None:
            return self.captured_image.organization_id
        if self.build_job is not None:
            return self.build_job.owner_organization_id
        return self.runner.organization_id

    @override
    def check_update(self) -> None:
        """Keep generation identity, process definitions and build target."""
        previous = (
            type(self)
            .objects.filter(id=self.id)
            .values(*IMAGE_IDENTITY_FIELDS, "runner_ref", "process_definitions")
            .first()
        )
        if previous is None:
            return
        if previous["process_definitions"] != self.process_definitions:
            raise ValueError("Image process definitions are immutable")
        if any(previous[key] != getattr(self, key) for key in IMAGE_IDENTITY_FIELDS):
            raise ValueError("Image generation identity is immutable")
        if previous["runner_ref"] and previous["runner_ref"] != self.runner_ref:
            raise ValueError("Image generation target is immutable")


class DeletionApproval(DeletionGraph, total=False):
    """The stored approval: the graph plus the bookkeeping retries add."""

    #: Bounded retries spent per graph key since the request was last reopened.
    retry_counts: dict[str, int]
    #: Child task ids that failed and were replaced by a retry.
    failed_children: list[str]


class ImageDeletionRequest(models.Model):
    """Durable approval and tombstone; child execution remains Task-owned."""

    id = uuid_primary_key()
    organization: models.ForeignKey[Organization | None] = models.ForeignKey(
        "organizations.Organization",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        help_text=(
            "The organization owning the target. Null: an instance-owned target, "
            "a global recipe's build on an instance runner."
        ),
    )
    organization_id: uuid.UUID | None
    requested_by: models.ForeignKey[User | None] = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL
    )
    requested_by_id: int | None
    target_type: models.CharField[str, str] = models.CharField(max_length=20)
    target_id: models.UUIDField[uuid.UUID, uuid.UUID] = models.UUIDField()
    mode: models.CharField[str, str] = models.CharField(
        max_length=12, default="deferred"
    )
    phase: models.CharField[str, str] = models.CharField(
        max_length=32, default="waiting_inventory"
    )
    diagnostic = diagnostic_text()
    fingerprint: models.CharField[str, str] = models.CharField(
        max_length=64, blank=True
    )
    #: Set as the approved graph; retries add their bookkeeping keys.
    approval: models.JSONField[DeletionGraph | DeletionApproval, DeletionApproval] = (
        models.JSONField(default=dict)
    )
    previous: models.JSONField[dict[str, str], dict[str, str]] = models.JSONField(
        default=dict
    )
    children: models.JSONField[dict[str, str], dict[str, str]] = models.JSONField(
        default=dict
    )
    released_at: models.DateTimeField[datetime | None, datetime | None] = (
        models.DateTimeField(null=True)
    )
    created_at = creation_timestamp()
    updated_at = update_timestamp()

    class Meta:
        constraints = [
            # A target has exactly one owner, so its id alone identifies it.
            models.UniqueConstraint(
                fields=["target_type", "target_id"],
                condition=~models.Q(phase__in=["completed", "cancelled"]),
                name="unique_live_image_deletion",
            )
        ]

    def __str__(self) -> str:
        return (
            f"ImageDeletionRequest({self.target_type}:{self.target_id}, {self.phase})"
        )
