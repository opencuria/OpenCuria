"""Workspaces, their tasks, background processes and durable lifecycle requests."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import TYPE_CHECKING

from django.conf import settings
from django.db import models
from django.utils import timezone

from apps.runners.enums import ProcessStatus, TaskStatus, TaskType
from common.models import creation_timestamp, update_timestamp, uuid_primary_key
from common.workspace_lifecycle import WorkspaceOperation, WorkspaceStatus
from common.workspace_sharing import WorkspaceSharing

from .fields import (
    blank_text,
    counter,
    diagnostic_text,
    optional_timestamp,
)
from .images import ImageInstance
from .runners import Runner

if TYPE_CHECKING:
    from apps.accounts.models import User
    from apps.credentials.models import Credential
    from apps.organizations.models import Organization


class Workspace(models.Model):
    """
    A workspace managed by a runner — maps to a QEMU/KVM VM.

    The backend is the source of truth for workspace state.
    """

    id = uuid_primary_key()
    runner: models.ForeignKey[Runner] = models.ForeignKey(
        Runner,
        on_delete=models.CASCADE,
        related_name="workspaces",
    )
    runner_id: uuid.UUID
    organization: models.ForeignKey[Organization] = models.ForeignKey(
        "organizations.Organization",
        # An organization's own runner takes its workspaces along; one whose
        # workspaces live on an instance runner cannot orphan their VMs.
        on_delete=models.RESTRICT,
        related_name="workspaces",
        help_text=(
            "The organization the workspace belongs to. Instance runners host "
            "workspaces of every organization."
        ),
    )
    organization_id: uuid.UUID
    status: models.CharField[str, str] = models.CharField(
        max_length=20,
        choices=WorkspaceStatus.choices,
        default=WorkspaceStatus.CREATING,
    )
    current_task: models.ForeignKey[Task | None] = models.ForeignKey(
        "runners.Task",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="current_for_workspaces",
    )
    current_task_id: uuid.UUID | None
    active_operation: models.CharField[str | None, str | None] = models.CharField(  # noqa: DJ001 -- NULL is "no operation" in queries, API and realtime
        max_length=32,
        choices=WorkspaceOperation.choices,
        null=True,
        blank=True,
    )
    name: models.CharField[str, str] = models.CharField(
        max_length=255, default="", blank=True
    )
    qemu_vcpus: models.PositiveSmallIntegerField[int, int] = (
        models.PositiveSmallIntegerField()
    )
    qemu_memory_mb: models.PositiveIntegerField[int, int] = (
        models.PositiveIntegerField()
    )
    qemu_disk_size_gb: models.PositiveIntegerField[int, int] = (
        models.PositiveIntegerField()
    )
    desktop_width: models.PositiveIntegerField[int, int] = models.PositiveIntegerField(
        default=1920,
        help_text=(
            "Fixed Xvnc framebuffer width in pixels. Applied the next "
            "time the desktop starts."
        ),
    )
    desktop_height: models.PositiveIntegerField[int, int] = models.PositiveIntegerField(
        default=1080,
        help_text=(
            "Fixed Xvnc framebuffer height in pixels. Applied the next "
            "time the desktop starts."
        ),
    )
    base_image_instance: models.ForeignKey[ImageInstance] = models.ForeignKey(
        "runners.ImageInstance",
        on_delete=models.PROTECT,
        related_name="dependent_workspaces",
        help_text="The concrete runtime image this workspace was created from.",
    )
    base_image_instance_id: uuid.UUID
    pending_base_image_instance: models.ForeignKey[ImageInstance | None] = (
        models.ForeignKey(
            "runners.ImageInstance",
            on_delete=models.PROTECT,
            null=True,
            blank=True,
            related_name="pending_workspaces",
            help_text=(
                "Target image version of an in-flight or failed recreate. It pins "
                "the version until the workspace has been provisioned from it."
            ),
        )
    )
    pending_base_image_instance_id: uuid.UUID | None
    credentials: models.ManyToManyField[Credential, models.Model] = (
        models.ManyToManyField(
            "credentials.Credential",
            blank=True,
            related_name="workspaces",
            help_text=(
                "Credentials currently attached to this workspace. These are used "
                "when checking agent availability and when injecting env vars or "
                "SSH keys into the workspace runtime."
            ),
        )
    )
    credentials_present: models.BooleanField[bool, bool] = models.BooleanField(
        default=False,
        help_text=(
            "True if credential material is currently on the workspace disk. "
            "Set after a successful inject; cleared only after a controlled stop "
            "removes the secrets. External stops leave this true."
        ),
    )
    created_by: models.ForeignKey[User] = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="workspaces",
    )
    created_by_id: int
    sharing: models.CharField[str, str] = models.CharField(
        max_length=16,
        choices=WorkspaceSharing.choices,
        default=WorkspaceSharing.PRIVATE,
        db_default=WorkspaceSharing.PRIVATE,
        help_text=(
            "How far the owner shares the workspace with the active members of "
            "its organization; each level includes the ones below it."
        ),
    )
    last_activity_at: models.DateTimeField[datetime, datetime] = models.DateTimeField(
        default=timezone.now,
        help_text="Timestamp of the most recent user- or session-driven activity.",
    )
    disk_used_bytes: models.BigIntegerField[int | None, int | None] = (
        models.BigIntegerField(
            null=True,
            blank=True,
            help_text="Last observed bytes used on the workspace filesystem.",
        )
    )
    disk_free_bytes: models.BigIntegerField[int | None, int | None] = (
        models.BigIntegerField(
            null=True,
            blank=True,
            help_text="Last observed writable bytes on the workspace filesystem.",
        )
    )
    disk_total_bytes: models.BigIntegerField[int | None, int | None] = (
        models.BigIntegerField(
            null=True,
            blank=True,
            help_text="Last observed size of the workspace filesystem.",
        )
    )
    disk_usage_observed_at = optional_timestamp(
        help_text="When the workspace filesystem usage was last observed."
    )
    delete_requested_at = optional_timestamp()
    delete_started_at = optional_timestamp()
    delete_confirmed_at = optional_timestamp()
    delete_last_error = blank_text()
    delete_attempt_count = counter()
    lifecycle_error = blank_text(
        help_text="Why the latest lifecycle operation failed. Kept after its fence is "
        "released and cleared when the next lifecycle operation starts."
    )
    created_at = creation_timestamp()
    updated_at = update_timestamp()
    #: Whether an agent session is busy; set by service reads, never stored.
    has_active_harness_session: bool = False

    class Meta:
        db_table = "runners_workspace"
        ordering = ["-created_at"]

    def __str__(self) -> str:
        return f"Workspace({self.name}, {self.status})"

    @property
    def intervention_required(self) -> bool:
        """A failed task retains its fence until automatic runner verification."""
        return self._failed_fence() is not None

    @property
    def lifecycle_diagnostic(self) -> str:
        """Explain a retained fence, otherwise the latest lifecycle failure."""
        failed = self._failed_fence()
        return self.lifecycle_error if failed is None else failed.error

    @property
    def guest_os(self) -> str:
        """Operating system of the guest, inherited from the workspace image."""
        return self.base_image_instance.guest_os

    def _failed_fence(self) -> Task | None:
        """Return the failed task that still holds the lifecycle fence."""
        task = self.current_task
        return task if task is not None and task.status == "failed" else None


class Task(models.Model):
    """
    Correlates a backend command with a runner response.

    Every operation dispatched to a runner (create workspace, lifecycle,
    terminal, harness RPC, etc.) creates a Task record. The runner
    references the task_id in its response events so the backend can
    match results to requests.
    """

    id = uuid_primary_key()
    runner: models.ForeignKey[Runner] = models.ForeignKey(
        Runner,
        on_delete=models.CASCADE,
        related_name="tasks",
    )
    runner_id: uuid.UUID
    workspace: models.ForeignKey[Workspace | None] = models.ForeignKey(
        Workspace,
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="tasks",
    )
    workspace_id: uuid.UUID | None
    type: models.CharField[str, str] = models.CharField(
        max_length=40, choices=TaskType.choices
    )
    status: models.CharField[str, str] = models.CharField(
        max_length=20,
        choices=TaskStatus.choices,
        default=TaskStatus.PENDING,
    )
    requested_by: models.ForeignKey[User | None] = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
        # Tasks are found by their id; an index would lock the table to build it.
        db_index=False,
        help_text="Who asked for a terminal; empty for every other task.",
    )
    requested_by_id: int | None
    requesting_client: models.CharField[str, str] = models.CharField(
        max_length=128,
        blank=True,
        default="",
        db_default="",
        help_text="Socket.IO session that asked for a terminal and receives it.",
    )
    error = blank_text()
    created_at = creation_timestamp()
    completed_at = optional_timestamp()
    lifecyclecommand: LifecycleCommand

    class Meta:
        db_table = "runners_task"
        ordering = ["-created_at"]

    def __str__(self) -> str:
        return f"Task({str(self.id)[:8]}, {self.type}, {self.status})"


def _child_task() -> models.ForeignKey[Task | None]:
    """Return the task of a durable request's current phase (protected)."""
    return models.ForeignKey(Task, null=True, on_delete=models.PROTECT)


class WorkspaceProcess(models.Model):
    """
    A backend-tracked background process running inside a workspace.

    The process ``name`` is the identity of a persistent application
    within its workspace (unique per workspace, case-sensitive). Starting
    an existing name reuses the same row (stable id), bumps ``run_count``
    and writes a fresh log file — earlier logs are kept. The backend is
    the source of truth for process bookkeeping (status, exit code, pid,
    log path, run count). The runner owns the actual OS process and
    reports live state via ``harness:process_*`` RPC results and the
    per-workspace ``processes`` heartbeat payload. Log content stays
    decentralised as files inside the workspace
    (``.opencuria/processes/<id>_r<run>.log``); agents read them via
    file tools. Processes are
    workspace-bound: stopping or removing the workspace kills them.
    There is no auto-restart — every run is explicit (same name).

    Temporary processes (``kind=TEMP``) are session-scoped: they run at
    most until the owning harness run finishes. The harness cleanup hook
    stops all running temp processes of the finished session; the rows
    stay in the DB (finished, non-running). Temp names are unique per
    ``(workspace, name, session_id)`` so parallel sessions never collide.
    """

    id = uuid_primary_key()
    workspace: models.ForeignKey[Workspace] = models.ForeignKey(
        Workspace,
        on_delete=models.CASCADE,
        related_name="processes",
        help_text=(
            "Workspace this process runs in. "
            "Deleting the workspace deletes its processes."
        ),
    )
    workspace_id: uuid.UUID
    name: models.CharField[str, str] = models.CharField(
        max_length=255,
        default="",
        blank=False,
        help_text=(
            "Identity of this persistent application within its workspace. "
            "Unique per workspace (case-sensitive); restarts reuse the row."
        ),
    )
    run_count = counter(help_text="Number of starts of this named application.")
    kind: models.CharField[str, str] = models.CharField(
        max_length=20,
        default="persistent",
        help_text=(
            "persistent: workspace-global app (name unique per workspace). "
            "temp: session-scoped helper (name unique per workspace+session), "
            "stopped automatically when the owning harness run finishes."
        ),
    )
    command: models.TextField[str, str] = models.TextField(
        help_text="Shell command the process was started with.",
    )
    workdir: models.CharField[str, str] = models.CharField(
        max_length=1024, default="/workspace"
    )
    pid: models.IntegerField[int | None, int | None] = models.IntegerField(
        null=True, blank=True
    )
    log_path: models.CharField[str, str] = models.CharField(
        max_length=1024, blank=True, default=""
    )
    status: models.CharField[str, str] = models.CharField(
        max_length=20,
        choices=ProcessStatus.choices,
        default=ProcessStatus.RUNNING,
    )
    exit_code: models.IntegerField[int | None, int | None] = models.IntegerField(
        null=True, blank=True
    )
    created_by: models.ForeignKey[User | None] = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="workspace_processes",
    )
    created_by_id: int | None
    session_id: models.UUIDField[uuid.UUID | None, uuid.UUID | None] = models.UUIDField(
        null=True,
        blank=True,
        db_index=True,
        help_text=(
            "Agent run (harness session) that owns this process. "
            "Informational for persistent processes; required for temp "
            "processes (scope of the temp name + cleanup hook target)."
        ),
    )
    preview_key: models.CharField[str | None, str | None] = models.CharField(
        max_length=32,
        null=True,
        blank=True,
        unique=True,
        help_text=(
            "Random key of the persistent process's web preview (its host "
            "name with PREVIEW_DOMAIN); never derived from names."
        ),
    )
    preview_port: models.PositiveIntegerField[int | None, int | None] = (
        models.PositiveIntegerField(
            null=True,
            blank=True,
            unique=True,
            help_text="Port of the web preview from PREVIEW_PORTS (port mode).",
        )
    )
    started_at = creation_timestamp()
    ended_at = optional_timestamp()
    updated_at = update_timestamp()

    class Meta:
        db_table = "runners_workspace_process"
        ordering = ["-started_at"]
        indexes = [
            models.Index(
                fields=["workspace", "session_id", "status"],
                name="process_ws_session_status_idx",
            ),
        ]
        constraints = [
            models.UniqueConstraint(
                fields=["workspace", "name"],
                condition=models.Q(kind="persistent"),
                name="uniq_workspace_process_name",
            ),
            models.UniqueConstraint(
                fields=["workspace", "name", "session_id"],
                condition=models.Q(kind="temp"),
                name="uniq_workspace_temp_process_name",
            ),
        ]

    def __str__(self) -> str:
        return f"WorkspaceProcess({str(self.id)[:8]}, {self.status})"


class LifecycleCommand(models.Model):
    """One durable intent/outbox per Task, not a second execution state machine."""

    task: models.OneToOneField[Task] = models.OneToOneField(
        Task, primary_key=True, on_delete=models.CASCADE
    )
    task_id: uuid.UUID
    event: models.CharField[str, str] = models.CharField(max_length=80, blank=True)
    #: The operation payload; services build and read it key by key.
    payload: models.JSONField[dict[str, object], dict[str, object]] = models.JSONField(
        default=dict
    )
    target: models.CharField[str, str] = models.CharField(max_length=512, blank=True)
    attempt: models.PositiveIntegerField[int, int] = models.PositiveIntegerField(
        default=1
    )
    deliveries = counter()
    phase: models.CharField[str, str] = models.CharField(
        max_length=40, default="intent"
    )
    heartbeat_at: models.DateTimeField[datetime | None, datetime | None] = (
        models.DateTimeField(null=True)
    )
    created_at = creation_timestamp()
    deadline_at: models.DateTimeField[datetime, datetime] = models.DateTimeField()
    next_delivery_at: models.DateTimeField[datetime, datetime] = models.DateTimeField(
        default=timezone.now
    )
    lease_until: models.DateTimeField[datetime, datetime] = models.DateTimeField(
        default=timezone.now
    )

    def __str__(self) -> str:
        return f"LifecycleCommand({self.task_id}, {self.event}, {self.phase})"


class CaptureRequest(models.Model):
    """Durable QEMU stop/capture/resume orchestration, separate from Task execution."""

    id = uuid_primary_key()
    workspace: models.ForeignKey[Workspace] = models.ForeignKey(
        Workspace, on_delete=models.PROTECT
    )
    workspace_id: uuid.UUID
    image: models.OneToOneField[ImageInstance] = models.OneToOneField(
        "runners.ImageInstance", on_delete=models.PROTECT
    )
    image_id: uuid.UUID
    phase: models.CharField[str, str] = models.CharField(max_length=32, default="stop")
    prior_running: models.BooleanField[bool, bool] = models.BooleanField(default=False)
    resume_suppressed: models.BooleanField[bool, bool] = models.BooleanField(
        default=False
    )
    child = _child_task()
    child_id: uuid.UUID | None
    diagnostic = diagnostic_text()
    created_at = creation_timestamp()

    def __str__(self) -> str:
        return f"CaptureRequest({self.workspace_id}, {self.phase})"


class WorkspaceRecreateRequest(models.Model):
    """Durable remove/create/stop orchestration that keeps the workspace identity.

    Used for reset (same version), update (latest version) and the automatic
    replacement after a capture. The target version lives on
    ``Workspace.pending_base_image_instance`` until the old runtime is removed.
    """

    class Reason(models.TextChoices):
        RESET = "reset", "Reset"
        UPDATE = "update", "Update"
        CAPTURE = "capture", "Capture"

    id = uuid_primary_key()
    workspace: models.ForeignKey[Workspace] = models.ForeignKey(
        Workspace, on_delete=models.PROTECT, related_name="recreate_requests"
    )
    workspace_id: uuid.UUID
    reason: models.CharField[str, str] = models.CharField(
        max_length=16, choices=Reason.choices
    )
    phase: models.CharField[str, str] = models.CharField(
        max_length=16, default="remove"
    )
    final_running: models.BooleanField[bool, bool] = models.BooleanField(default=True)
    child = _child_task()
    child_id: uuid.UUID | None
    diagnostic = diagnostic_text()
    requested_by: models.ForeignKey[User | None] = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL
    )
    requested_by_id: int | None
    created_at = creation_timestamp()
    updated_at = update_timestamp()

    class Meta:
        db_table = "runners_workspace_recreate_request"
        ordering = ["-created_at"]

    def __str__(self) -> str:
        return f"WorkspaceRecreateRequest({self.workspace_id}, {self.reason}, {self.phase})"
