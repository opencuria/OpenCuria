"""External engine run attempts and encrypted transcripts."""

from __future__ import annotations

import uuid
from typing import TYPE_CHECKING

from django.db import models
from django.utils import timezone

from common.models import creation_timestamp, uuid_primary_key

if TYPE_CHECKING:
    from datetime import datetime

    from apps.accounts.models import User
    from apps.harness.models.sessions import HarnessMessage, HarnessSession


class HarnessRunStatus(models.TextChoices):
    """Durable lifecycle states of one external-engine attempt."""

    STARTING = "starting", "Starting"
    RUNNING = "running", "Running"
    CLOSING = "closing", "Closing"
    COMPLETED = "completed", "Completed"
    INTERRUPTED = "interrupted", "Interrupted"
    ERROR = "error", "Error"


class HarnessRun(models.Model):
    """Durable attempt ownership for an engine-backed assistant turn.

    The owner token fences writes from a worker after its lease has been
    superseded. Lease identity is metadata only; credentials and prompt data
    must never be stored here.
    """

    session_id: uuid.UUID
    assistant_message_id: uuid.UUID
    initiated_by_id: int | None
    id = uuid_primary_key()
    session: models.ForeignKey[HarnessSession] = models.ForeignKey(
        "harness.HarnessSession",
        on_delete=models.CASCADE,
        related_name="runs",
    )
    assistant_message: models.OneToOneField[HarnessMessage] = models.OneToOneField(
        "harness.HarnessMessage",
        on_delete=models.CASCADE,
        related_name="run_attempt",
    )
    organization_id: models.UUIDField[uuid.UUID, uuid.UUID] = models.UUIDField(
        help_text="Organization snapshot for durable attempt scoping."
    )
    initiated_by: models.ForeignKey[User | None] = models.ForeignKey(
        "accounts.User",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="harness_runs",
    )
    harness_id: models.CharField[str, str] = models.CharField(
        max_length=16, default="claude"
    )
    status: models.CharField[str, str] = models.CharField(
        max_length=16,
        choices=HarnessRunStatus.choices,
        default=HarnessRunStatus.STARTING,
        db_index=True,
    )
    owner_token: models.UUIDField[uuid.UUID, uuid.UUID] = models.UUIDField(
        default=uuid.uuid4, editable=False
    )
    heartbeat_at: models.DateTimeField[datetime, datetime] = models.DateTimeField(
        default=timezone.now, db_index=True
    )
    lease_id: models.UUIDField[uuid.UUID | None, uuid.UUID | None] = models.UUIDField(
        null=True, blank=True
    )
    lease_epoch: models.CharField[str, str] = models.CharField(
        max_length=128, blank=True, default=""
    )
    external_session_id: models.CharField[str, str] = models.CharField(
        max_length=64, blank=True, default=""
    )
    error: models.TextField[str, str] = models.TextField(blank=True, default="")
    created_at = creation_timestamp()
    completed_at: models.DateTimeField[datetime | None, datetime | None] = (
        models.DateTimeField(null=True, blank=True)
    )

    class Meta:
        db_table = "harness_run"
        ordering = ["created_at"]
        indexes = [
            models.Index(
                fields=["session", "status"], name="harness_run_session_status_idx"
            ),
        ]
        constraints = [
            models.UniqueConstraint(
                fields=["session"],
                condition=models.Q(
                    status__in=[
                        HarnessRunStatus.STARTING,
                        HarnessRunStatus.RUNNING,
                        HarnessRunStatus.CLOSING,
                    ]
                ),
                name="harness_run_one_live_per_session",
            ),
        ]

    def __str__(self) -> str:
        """Return an operationally useful but secret-free description."""
        return f"HarnessRun({str(self.id)[:8]}, {self.status})"


class HarnessTranscriptBatch(models.Model):
    """One encrypted, deduplicated engine transcript entry."""

    id = uuid_primary_key()
    session_id: uuid.UUID
    session: models.ForeignKey[HarnessSession] = models.ForeignKey(
        "harness.HarnessSession",
        on_delete=models.CASCADE,
        related_name="transcript_batches",
    )
    external_session_id: models.CharField[str, str] = models.CharField(max_length=64)
    subpath: models.CharField[str, str] = models.CharField(
        max_length=255, blank=True, default=""
    )
    digest: models.CharField[str, str] = models.CharField(max_length=64)
    payload_encrypted: models.TextField[str, str] = models.TextField()
    position: models.PositiveIntegerField[int, int] = models.PositiveIntegerField()
    created_at = creation_timestamp()

    class Meta:
        db_table = "harness_transcript_batch"
        ordering = ["position", "created_at", "id"]
        constraints = [
            models.UniqueConstraint(
                fields=["session", "external_session_id", "subpath", "digest"],
                name="harness_transcript_digest_uniq",
            ),
            models.UniqueConstraint(
                fields=["session", "external_session_id", "subpath", "position"],
                name="harness_transcript_position_uniq",
            ),
        ]

    def __str__(self) -> str:
        """Return a secret-free transcript record description."""
        return f"HarnessTranscriptBatch(session={self.session_id}, pos={self.position})"
