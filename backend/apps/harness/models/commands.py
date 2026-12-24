"""Persistent requests crossing the API/execution process boundary."""

from __future__ import annotations

import uuid
from typing import TYPE_CHECKING

from django.db import models

from common.models import creation_timestamp, uuid_primary_key

ADMISSION_COMMAND_KINDS = frozenset({"start", "edit"})
CONTROL_COMMAND_KINDS = frozenset(
    {
        "abort",
        "delete",
        "steer",
        "withdraw",
        "permission",
        "question",
    }
)

COMMAND_POLL_SECONDS = 1.0
"""How often a worker or waiter reads the queue without a wake signal."""

EXECUTION_HEARTBEAT_SECONDS = 2.0
"""How often a live execution worker renews its presence."""

EXECUTION_HEARTBEAT_TTL_SECONDS = 10.0
"""Presence older than this means the worker can no longer claim or finish work."""

if TYPE_CHECKING:
    from datetime import datetime

    from apps.harness.models.sessions import HarnessSession


class HarnessCommand(models.Model):
    """One durable request; claimed effects are never automatically executed twice."""

    class State(models.TextChoices):
        QUEUED = "queued"
        CLAIMED = "claimed"
        COMPLETED = "completed"

    id = uuid_primary_key()
    kind: models.CharField[str, str] = models.CharField(max_length=64)
    session_id: models.UUIDField[uuid.UUID | None, uuid.UUID | None] = models.UUIDField(
        null=True, blank=True, db_index=True
    )
    payload_encrypted: models.TextField[str, str] = models.TextField()
    state: models.CharField[str, str] = models.CharField(
        max_length=16, choices=State.choices, default=State.QUEUED
    )
    owner_id: models.UUIDField[uuid.UUID | None, uuid.UUID | None] = models.UUIDField(
        null=True, blank=True
    )
    result_encrypted: models.TextField[str, str] = models.TextField(
        blank=True, default=""
    )
    created_at = creation_timestamp()
    claimed_at: models.DateTimeField[datetime | None, datetime | None] = (
        models.DateTimeField(null=True, blank=True)
    )
    completed_at: models.DateTimeField[datetime | None, datetime | None] = (
        models.DateTimeField(null=True, blank=True)
    )

    class Meta:
        db_table = "harness_command"
        indexes = [
            models.Index(fields=["state", "created_at"], name="harness_command_queue"),
            models.Index(
                fields=["state", "kind", "created_at"], name="harness_command_lane"
            ),
        ]
        constraints = [
            models.CheckConstraint(
                condition=(
                    models.Q(
                        state="queued",
                        owner_id__isnull=True,
                        claimed_at__isnull=True,
                        completed_at__isnull=True,
                    )
                    | models.Q(
                        state="claimed",
                        owner_id__isnull=False,
                        claimed_at__isnull=False,
                        completed_at__isnull=True,
                    )
                    | models.Q(
                        state="completed",
                        owner_id__isnull=False,
                        claimed_at__isnull=False,
                        completed_at__isnull=False,
                    )
                ),
                name="harness_command_valid_state",
            )
        ]

    def __str__(self) -> str:
        """Return a payload-free representation of the command."""
        return f"HarnessCommand({self.kind}, {self.state})"


class HarnessExecutionHeartbeat(models.Model):
    """Presence of one execution worker lifetime while it accepts commands.

    API waiters use it to tell an absent worker apart from intended backpressure.
    """

    owner_id: models.UUIDField[uuid.UUID, uuid.UUID] = models.UUIDField(
        primary_key=True, editable=False
    )
    beat_at: models.DateTimeField[datetime, datetime] = models.DateTimeField(
        db_index=True
    )

    class Meta:
        db_table = "harness_execution_heartbeat"

    def __str__(self) -> str:
        """Return the worker and its last beat."""
        return f"HarnessExecutionHeartbeat({self.owner_id}, {self.beat_at})"


class HarnessSteeringSnapshot(models.Model):
    """Encrypted projection of the execution owner's current steering queue."""

    session_id: uuid.UUID
    session: models.OneToOneField[HarnessSession] = models.OneToOneField(
        "harness.HarnessSession",
        primary_key=True,
        on_delete=models.CASCADE,
        related_name="steering_snapshot",
    )
    payload_encrypted: models.TextField[str, str] = models.TextField()

    def __str__(self) -> str:
        """Return the session the snapshot belongs to (never its payload)."""
        return f"HarnessSteeringSnapshot({self.session_id})"
