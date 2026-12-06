"""Scheduled prompts, their dispatch ledger and the scheduler's lease."""

from __future__ import annotations

import uuid
from datetime import date, datetime, time
from typing import TYPE_CHECKING, Protocol

from django.db import models
from pydantic import JsonValue

from apps.organizations.models import owning_organization, owning_user
from common.models import creation_timestamp, update_timestamp, uuid_primary_key

if TYPE_CHECKING:
    from django.db.models.fields.related_descriptors import RelatedManager

    from apps.harness.models.sessions import HarnessMessage, HarnessSession


class ScheduledWorkspace(Protocol):
    """The columns of the ``runners.Workspace`` a schedule runs in it reads.

    Runner models stay inside the runners app, so schedules type the relation
    by what they use.
    """

    @property
    def id(self) -> uuid.UUID:
        """Return the workspace id."""
        ...

    @property
    def name(self) -> str:
        """Return the owner-private workspace name."""
        ...


class ScheduledTask(models.Model):
    """A user's one-time or recurring prompt bound to an owned workspace."""

    class Recurrence(models.TextChoices):
        ONCE = "once", "Once"
        DAILY = "daily", "Daily"
        WEEKLY = "weekly", "Weekly"
        CRON = "cron", "Cron"

    #: The task's run ledger (``ScheduledTaskRun.scheduled_task``).
    runs: RelatedManager[ScheduledTaskRun]
    id = uuid_primary_key()
    organization = owning_organization()
    organization_id: uuid.UUID
    owner = owning_user()
    owner_id: int
    workspace: models.ForeignKey[ScheduledWorkspace] = models.ForeignKey(
        "runners.Workspace", on_delete=models.CASCADE
    )
    workspace_id: uuid.UUID
    name: models.CharField[str, str] = models.CharField(max_length=255)
    prompt: models.TextField[str, str] = models.TextField()
    mode: models.CharField[str, str] = models.CharField(
        max_length=16,
        choices=(("plan", "Plan"), ("build", "Build")),
        default="build",
    )
    model: models.CharField[str, str] = models.CharField(
        max_length=255, blank=True, default=""
    )
    reasoning_effort: models.CharField[str, str] = models.CharField(
        max_length=50, blank=True, default=""
    )
    harness_id: models.CharField[str, str] = models.CharField(
        max_length=16, default="native"
    )
    skill_ids: models.JSONField[list[str], list[str]] = models.JSONField(
        default=list, blank=True
    )
    recurrence: models.CharField[str, str] = models.CharField(
        max_length=16, choices=Recurrence.choices
    )
    #: Weekly recurrence: 0 = Monday ... 6 = Sunday.
    weekdays: models.JSONField[list[int], list[int]] = models.JSONField(
        default=list, blank=True
    )
    # Only used by CRON recurrence; ``;``-separated five-field expressions.
    cron_expression: models.CharField[str, str] = models.CharField(
        max_length=1000, blank=True, default=""
    )
    # Only used by ONCE recurrence; the local date of its single occurrence.
    # The task disables itself once that occurrence is claimed or missed.
    run_date: models.DateField[date | None, date | None] = models.DateField(
        null=True, blank=True
    )
    local_time: models.TimeField[time, time] = models.TimeField()
    timezone_name: models.CharField[str, str] = models.CharField(
        max_length=64, default="UTC"
    )
    enabled: models.BooleanField[bool, bool] = models.BooleanField(default=True)
    is_deleted: models.BooleanField[bool, bool] = models.BooleanField(default=False)
    next_run_at: models.DateTimeField[datetime, datetime] = models.DateTimeField(
        db_index=True
    )
    created_at = creation_timestamp()
    updated_at = update_timestamp()

    class Meta:
        db_table = "scheduled_tasks_task"
        ordering = ["next_run_at", "created_at"]
        indexes = [
            models.Index(
                fields=["enabled", "next_run_at"], name="sched_enabled_next_idx"
            )
        ]

    def __str__(self) -> str:
        return self.name

    def run_settings(self) -> dict[str, object]:
        """Return how each run is configured and scheduled (JSON values).

        The API shows them and every run keeps a snapshot of them.
        """
        return {
            "prompt": self.prompt,
            "mode": self.mode,
            "model": self.model,
            "reasoning_effort": self.reasoning_effort,
            "harness_id": self.harness_id,
            "skill_ids": list(self.skill_ids or []),
            "recurrence": self.recurrence,
            "weekdays": list(self.weekdays or []),
            "cron_expression": self.cron_expression,
            "local_time": self.local_time.strftime("%H:%M"),
            "timezone_name": self.timezone_name,
        }


class ScheduledTaskSchedulerLease(models.Model):
    """Singleton database lease guarding the scheduler process."""

    key: models.PositiveSmallIntegerField[int, int] = models.PositiveSmallIntegerField(
        primary_key=True, default=1, editable=False
    )
    owner_token: models.UUIDField[uuid.UUID | None, uuid.UUID | None] = (
        models.UUIDField(null=True, blank=True)
    )
    expires_at: models.DateTimeField[datetime, datetime] = models.DateTimeField(
        db_index=True
    )

    class Meta:
        db_table = "scheduled_tasks_scheduler_lease"

    def __str__(self) -> str:
        return f"scheduler lease until {self.expires_at.isoformat()}"


class ScheduledTaskRun(models.Model):
    """One durable dispatch ledger row for a scheduled occurrence."""

    class Status(models.TextChoices):
        CLAIMED = "claimed", "Claimed"
        RUNNING = "running", "Running"
        SUCCEEDED = "succeeded", "Succeeded"
        ERROR = "error", "Error"
        SKIPPED = "skipped", "Skipped"
        INTERRUPTED = "interrupted", "Interrupted"

    id = uuid_primary_key()
    scheduled_task: models.ForeignKey[ScheduledTask | None] = models.ForeignKey(
        ScheduledTask,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="runs",
    )
    scheduled_task_id: uuid.UUID | None
    scheduled_for: models.DateTimeField[datetime, datetime] = models.DateTimeField()
    trigger: models.CharField[str, str] = models.CharField(
        max_length=16, default="scheduled"
    )
    configuration_snapshot: models.JSONField[
        dict[str, JsonValue], dict[str, JsonValue]
    ] = models.JSONField(default=dict, blank=True)
    status: models.CharField[str, str] = models.CharField(
        max_length=16, choices=Status.choices, default=Status.CLAIMED
    )
    session: models.ForeignKey[HarnessSession | None] = models.ForeignKey(
        "harness.HarnessSession",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="scheduled_task_runs",
    )
    session_id: uuid.UUID | None
    assistant_message: models.ForeignKey[HarnessMessage | None] = models.ForeignKey(
        "harness.HarnessMessage",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="scheduled_task_runs",
    )
    assistant_message_id: uuid.UUID | None
    started_at: models.DateTimeField[datetime | None, datetime | None] = (
        models.DateTimeField(null=True, blank=True)
    )
    finished_at: models.DateTimeField[datetime | None, datetime | None] = (
        models.DateTimeField(null=True, blank=True)
    )
    completion_check_pending: models.BooleanField[bool, bool] = models.BooleanField(
        default=False
    )
    error: models.TextField[str, str] = models.TextField(blank=True, default="")
    reason: models.CharField[str, str] = models.CharField(
        max_length=64, blank=True, default=""
    )
    created_at = creation_timestamp()

    class Meta:
        db_table = "scheduled_tasks_run"
        ordering = ["-scheduled_for"]
        constraints = [
            models.UniqueConstraint(
                fields=["scheduled_task", "scheduled_for"],
                name="sched_task_occurrence_uniq",
            )
        ]
        indexes = [
            models.Index(
                fields=["status", "scheduled_for"], name="sched_run_status_next_idx"
            )
        ]

    def __str__(self) -> str:
        return f"run {self.id} ({self.status})"
