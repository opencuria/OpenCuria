"""Image definitions, runner builds, captured images, image instances and deletions."""

from __future__ import annotations

import uuid
from typing import TYPE_CHECKING

from django.conf import settings
from django.db import models

from common.guest_os import LINUX, WINDOWS

from .runners import Runner
from .workspaces import Task, Workspace

if TYPE_CHECKING:
    from django.db.models.fields.related_descriptors import RelatedManager

GUEST_OS_CHOICES = ((LINUX, "Linux"), (WINDOWS, "Windows"))


class ImageDefinition(models.Model):
    """DB-managed definition of a buildable workspace image."""

    class Status(models.TextChoices):
        ACTIVE = "active", "Active"
        DEACTIVATED = "deactivated", "Deactivated"
        PENDING_DELETION = "pending_deletion", "Pending Deletion"
        DELETING = "deleting", "Deleting"
        DELETED = "deleted", "Deleted"
        DELETE_FAILED = "delete_failed", "Delete Failed"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    organization = models.ForeignKey(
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
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="created_image_definitions",
    )
    created_by_id: int | None
    name = models.CharField(max_length=255)
    description = models.TextField(blank=True, default="")
    base_distro = models.CharField(max_length=255, default="ubuntu:22.04")
    packages = models.JSONField(default=list, blank=True)
    env_vars = models.JSONField(default=dict, blank=True)
    custom_init_script = models.TextField(blank=True, default="")
    status = models.CharField(
        max_length=20,
        choices=Status.choices,
        default=Status.ACTIVE,
        help_text="Lifecycle status of the image definition.",
    )
    deactivated_at = models.DateTimeField(null=True, blank=True)
    delete_requested_at = models.DateTimeField(null=True, blank=True)
    delete_started_at = models.DateTimeField(null=True, blank=True)
    delete_confirmed_at = models.DateTimeField(null=True, blank=True)
    delete_last_error = models.TextField(blank=True, default="")
    delete_attempt_count = models.PositiveIntegerField(default=0)
    deleted_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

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

    @property
    def is_active(self) -> bool:
        """Whether the definition accepts new workspaces (derived from ``status``)."""
        return self.status == self.Status.ACTIVE

    @is_active.setter
    def is_active(self, value: bool) -> None:
        if self.status not in {self.Status.ACTIVE, self.Status.DEACTIVATED}:
            from common.exceptions import ConflictError

            raise ConflictError("Image definition is being removed")
        self.status = self.Status.ACTIVE if value else self.Status.DEACTIVATED

    @property
    def is_standard(self) -> bool:
        """Return True when this is a global/standard definition."""
        return self.organization_id is None

    def __str__(self) -> str:
        if self.organization_id:
            return f"ImageDefinition({self.name}, org={self.organization_id})"
        return f"ImageDefinition({self.name})"


class ImageRevision(models.Model):
    """Immutable recipe snapshot, including the exact input sent to the runner."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    definition = models.ForeignKey(
        ImageDefinition, on_delete=models.PROTECT, related_name="revisions"
    )
    definition_id: uuid.UUID
    digest = models.CharField(max_length=64)
    recipe = models.JSONField()
    rendered_input = models.JSONField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["definition", "digest"], name="unique_image_revision_digest"
            )
        ]

    def save(self, *args, **kwargs) -> None:
        if not self._state.adding:
            raise ValueError("Image revisions are immutable")
        super().save(*args, **kwargs)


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

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    image_definition = models.ForeignKey(
        ImageDefinition,
        on_delete=models.CASCADE,
        related_name="runner_builds",
    )
    image_definition_id: uuid.UUID
    runner = models.ForeignKey(
        Runner,
        on_delete=models.CASCADE,
        related_name="image_builds",
    )
    runner_id: uuid.UUID
    current_generation = models.ForeignKey(
        "ImageInstance",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="current_assignments",
    )
    current_generation_id: uuid.UUID | None
    pending_generation = models.ForeignKey(
        "ImageInstance",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="pending_assignments",
    )
    pending_generation_id: uuid.UUID | None

    status = models.CharField(
        max_length=20,
        choices=Status.choices,
        default=Status.PENDING,
    )
    build_log = models.TextField(blank=True, default="")
    build_task = models.ForeignKey(
        Task,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="build_jobs",
    )
    build_task_id: uuid.UUID | None
    deleting_task = models.ForeignKey(
        Task,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
        db_column="deleting_task_id",
    )
    deleting_task_id: uuid.UUID | None
    delete_requested_at = models.DateTimeField(null=True, blank=True)
    delete_started_at = models.DateTimeField(null=True, blank=True)
    delete_confirmed_at = models.DateTimeField(null=True, blank=True)
    delete_last_error = models.TextField(blank=True, default="")
    delete_attempt_count = models.PositiveIntegerField(default=0)
    built_at = models.DateTimeField(null=True, blank=True)
    deactivated_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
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


class CapturedImage(models.Model):
    """A versioned line of workspace captures owned by one user on one runner."""

    class Status(models.TextChoices):
        ACTIVE = "active", "Active"
        PENDING_DELETION = "pending_deletion", "Pending Deletion"
        DELETED = "deleted", "Deleted"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    organization = models.ForeignKey(
        "organizations.Organization",
        on_delete=models.CASCADE,
        related_name="captured_images",
    )
    organization_id: uuid.UUID
    runner = models.ForeignKey(
        Runner,
        on_delete=models.CASCADE,
        related_name="captured_images",
    )
    runner_id: uuid.UUID
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="captured_images",
    )
    created_by_id: int | None
    name = models.CharField(max_length=255)
    status = models.CharField(
        max_length=20,
        choices=Status.choices,
        default=Status.ACTIVE,
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "runners_captured_image"
        ordering = ["name", "-created_at"]

    def __str__(self) -> str:
        return f"CapturedImage({self.name}, status={self.status})"


class ImageInstance(models.Model):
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

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    runner = models.ForeignKey(
        Runner,
        on_delete=models.CASCADE,
        related_name="image_instances",
    )
    runner_id: uuid.UUID
    origin_type = models.CharField(
        max_length=32,
        choices=OriginType.choices,
        default=OriginType.WORKSPACE_CAPTURE,
    )
    origin_definition = models.ForeignKey(
        ImageDefinition,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="image_instances",
    )
    origin_definition_id: uuid.UUID | None
    origin_workspace = models.ForeignKey(
        Workspace,
        on_delete=models.SET_NULL,
        related_name="captured_image_instances",
        null=True,
        blank=True,
    )
    origin_workspace_id: uuid.UUID | None
    build_job = models.ForeignKey(
        ImageBuildJob,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="generations",
    )
    build_job_id: uuid.UUID | None
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        related_name="image_instances",
        null=True,
        blank=True,
        help_text="The user who created this image instance.",
    )
    created_by_id: int | None
    revision = models.ForeignKey(
        ImageRevision,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="generations",
    )
    revision_id: uuid.UUID | None
    captured_image = models.ForeignKey(
        CapturedImage,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="versions",
    )
    captured_image_id: uuid.UUID | None
    generation = models.PositiveIntegerField(
        null=True,
        blank=True,
        help_text="Version number within the image line (build job or capture).",
    )
    message = models.TextField(
        blank=True,
        default="",
        db_default="",
        help_text="Short description of what changed in this version.",
    )
    process_definitions = models.JSONField(
        default=list,
        blank=True,
        help_text=(
            "Persistent process definitions captured with this version "
            "(name, command, workdir); restored without starting them."
        ),
    )
    min_disk_size_gb = models.PositiveIntegerField(
        null=True,
        blank=True,
        help_text="Smallest workspace disk (GiB) that can hold this captured version.",
    )
    guest_os = models.CharField(
        max_length=16,
        choices=GUEST_OS_CHOICES,
        default=LINUX,
        db_default=LINUX,
        help_text="Operating system of the guest; fixed when the version is created.",
    )

    runner_ref = models.CharField(
        max_length=512,
        blank=True,
        default="",
        help_text=("QCOW2 image reference on the runner."),
    )
    name = models.CharField(
        max_length=255,
        help_text="Human-readable image instance name.",
    )
    size_bytes = models.BigIntegerField(
        null=True,
        blank=True,
        default=None,
        help_text="Image instance size in bytes.",
    )
    status = models.CharField(
        max_length=20,
        choices=Status.choices,
        default=Status.READY,
        help_text="Lifecycle status of the image instance.",
    )
    creating_task = models.ForeignKey(
        Task,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
        db_column="creating_task_id",
    )
    creating_task_id: uuid.UUID | None
    deleting_task = models.ForeignKey(
        Task,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
        db_column="deleting_task_id",
    )
    deleting_task_id: uuid.UUID | None
    delete_requested_at = models.DateTimeField(
        null=True,
        blank=True,
        help_text="When deletion was first requested.",
    )
    delete_started_at = models.DateTimeField(
        null=True,
        blank=True,
        help_text="When the runner began physical deletion.",
    )
    delete_confirmed_at = models.DateTimeField(
        null=True,
        blank=True,
        help_text="When the runner confirmed deletion.",
    )
    delete_last_error = models.TextField(
        blank=True,
        default="",
        help_text="Last error message from a deletion attempt.",
    )
    delete_attempt_count = models.PositiveIntegerField(
        default=0,
        help_text="Number of deletion attempts.",
    )
    deleted_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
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

    def save(self, *args, **kwargs) -> None:
        """Generation identity, process definitions and build target are write-once."""
        if not self._state.adding:
            identity_fields = (
                "runner_id",
                "origin_type",
                "origin_definition_id",
                "build_job_id",
                "captured_image_id",
                "revision_id",
                "generation",
                "guest_os",
            )
            previous = (
                type(self)
                .objects.filter(id=self.id)
                .values(*identity_fields, "runner_ref", "process_definitions")
                .first()
            )
            if previous is not None:
                if previous["process_definitions"] != self.process_definitions:
                    raise ValueError("Image process definitions are immutable")
                if any(previous[key] != getattr(self, key) for key in identity_fields):
                    raise ValueError("Image generation identity is immutable")
                if previous["runner_ref"] and previous["runner_ref"] != self.runner_ref:
                    raise ValueError("Image generation target is immutable")
        super().save(*args, **kwargs)

    def __str__(self) -> str:
        return (
            "ImageInstance("
            f"{self.name}, origin_type={self.origin_type}, status={self.status})"
        )


class ImageDeletionRequest(models.Model):
    """Durable approval and tombstone; child execution remains Task-owned."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    organization = models.ForeignKey(
        "organizations.Organization", on_delete=models.PROTECT
    )
    organization_id: uuid.UUID
    requested_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL
    )
    requested_by_id: int | None
    target_type = models.CharField(max_length=20)
    target_id = models.UUIDField()
    mode = models.CharField(max_length=12, default="deferred")
    phase = models.CharField(max_length=32, default="waiting_inventory")
    diagnostic = models.TextField(blank=True)
    fingerprint = models.CharField(max_length=64, blank=True)
    approval = models.JSONField(default=dict)
    previous = models.JSONField(default=dict)
    children = models.JSONField(default=dict)
    released_at = models.DateTimeField(null=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["organization", "target_type", "target_id"],
                condition=~models.Q(phase__in=["completed", "cancelled"]),
                name="unique_live_image_deletion",
            )
        ]
