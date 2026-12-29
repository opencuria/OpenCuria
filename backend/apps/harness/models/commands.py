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

EXECUTION_DEAD_AFTER_SECONDS = 30.0
"""Presence older than this makes a worker a candidate for being dead.

Nobody takes over its work before it was also seen without a beat for
``EXECUTION_DEAD_OBSERVED_SECONDS`` by a worker whose own beats succeeded: a
database outage stops every worker's beats at once.
"""

EXECUTION_DEAD_OBSERVED_SECONDS = 60.0
"""How long a stale worker is watched before it counts as dead."""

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
    #: The client's own id of what it asks for, a message or a change; it may repeat
    #: the request under it. Null for a request without one.
    client_message_id: models.UUIDField[uuid.UUID | None, uuid.UUID | None] = (
        models.UUIDField(null=True, blank=True)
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
            ),
            models.UniqueConstraint(
                fields=["session_id", "client_message_id"],
                condition=models.Q(client_message_id__isnull=False),
                name="harness_command_client_message",
            ),
        ]

    def __str__(self) -> str:
        """Return a payload-free representation of the command."""
        return f"HarnessCommand({self.kind}, {self.state})"


class ExecutionWorkerState(models.TextChoices):
    """What one execution worker may do."""

    #: Admits runs and owns the scheduler and recovery; at most one worker.
    ACTIVE = "active", "Active"
    #: Finishes or hands over the runs it owns, then exits.
    DRAINING = "draining", "Draining"
    #: Of a superseded release: owns nothing until the active worker is dead.
    STANDBY = "standby", "Standby"


class HarnessExecutionHeartbeat(models.Model):
    """One execution worker lifetime: its presence, release and state.

    API waiters use it to tell an absent worker apart from intended
    backpressure. Workers of the previous release insert rows with their owner
    and beat only, so every other column has a database default.
    """

    owner_id: models.UUIDField[uuid.UUID, uuid.UUID] = models.UUIDField(
        primary_key=True, editable=False
    )
    beat_at: models.DateTimeField[datetime, datetime] = models.DateTimeField(
        db_index=True
    )
    version: models.CharField[str, str] = models.CharField(
        max_length=64, blank=True, default="", db_default=""
    )
    release: models.CharField[str, str] = models.CharField(
        max_length=64, blank=True, default="", db_default=""
    )
    state: models.CharField[str, str] = models.CharField(
        max_length=16,
        choices=ExecutionWorkerState.choices,
        default=ExecutionWorkerState.ACTIVE,
        db_default=ExecutionWorkerState.ACTIVE,
    )
    #: Unset only on rows of the previous release's worker.
    started_at: models.DateTimeField[datetime | None, datetime | None] = (
        models.DateTimeField(null=True, blank=True)
    )
    draining_since: models.DateTimeField[datetime | None, datetime | None] = (
        models.DateTimeField(null=True, blank=True)
    )
    #: ``execution_pause``: until then the worker admits nothing.
    paused_until: models.DateTimeField[datetime | None, datetime | None] = (
        models.DateTimeField(null=True, blank=True)
    )

    class Meta:
        db_table = "harness_execution_heartbeat"

    def __str__(self) -> str:
        """Return the worker, its state and its last beat."""
        return f"HarnessExecutionHeartbeat({self.owner_id}, {self.state})"


class HarnessExecutionRelease(models.Model):
    """Which release superseded which: the one with the higher rank won.

    Kept apart from the workers, whose rows end with them: a worker of a
    superseded release that is started again must still know that it was.
    """

    release: models.CharField[str, str] = models.CharField(
        max_length=64, primary_key=True
    )
    rank: models.PositiveIntegerField[int, int] = models.PositiveIntegerField(
        unique=True
    )

    class Meta:
        db_table = "harness_execution_release"

    def __str__(self) -> str:
        """Return the release and its rank."""
        return f"HarnessExecutionRelease({self.release}, {self.rank})"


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
