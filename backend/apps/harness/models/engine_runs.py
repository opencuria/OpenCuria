"""Durable runs of all engines."""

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
    """Durable lifecycle states of one run."""

    STARTING = "starting", "Starting"
    RUNNING = "running", "Running"
    CLOSING = "closing", "Closing"
    COMPLETED = "completed", "Completed"
    INTERRUPTED = "interrupted", "Interrupted"
    ERROR = "error", "Error"


#: A run in one of these states still occupies its session.
LIVE_RUN_STATUSES = (
    HarnessRunStatus.STARTING,
    HarnessRunStatus.RUNNING,
    HarnessRunStatus.CLOSING,
)


class HarnessHandoverStatus(models.TextChoices):
    """Where a run is on its way from a draining worker to the active one."""

    NONE = "", "None"
    #: Its worker asked it to pause at its next safe point.
    REQUESTED = "requested", "Requested"
    #: Paused without a worker; the active worker adopts it.
    READY = "ready", "Ready"


class HarnessRun(models.Model):
    """Durable ownership of one assistant turn, for every engine.

    The execution worker in ``worker_id`` drives the run. The owner token fences
    its writes: whoever takes the run over rotates the token, and every write of
    the former owner fails from then on. Lease identity is metadata only;
    credentials and prompt data must never be stored here in plain text.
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
    #: LEGACY(engine-session-copies): only releases before 1.0 write and read it.
    external_session_id: models.CharField[str, str] = models.CharField(
        max_length=64, blank=True, default=""
    )
    error: models.TextField[str, str] = models.TextField(blank=True, default="")
    created_at = creation_timestamp()
    completed_at: models.DateTimeField[datetime | None, datetime | None] = (
        models.DateTimeField(null=True, blank=True)
    )
    #: Unset without an owner and on runs of the previous release.
    worker_id: models.UUIDField[uuid.UUID | None, uuid.UUID | None] = models.UUIDField(
        null=True, blank=True
    )
    handover_status: models.CharField[str, str] = models.CharField(
        max_length=16,
        choices=HarnessHandoverStatus.choices,
        blank=True,
        default=HarnessHandoverStatus.NONE,
        db_default=HarnessHandoverStatus.NONE,
    )
    handover_requested_at: models.DateTimeField[datetime | None, datetime | None] = (
        models.DateTimeField(null=True, blank=True)
    )
    #: What the next worker needs to continue the run (encrypted JSON).
    handover_state_encrypted: models.TextField[str, str] = models.TextField(
        blank=True, default="", db_default=""
    )
    handover_count: models.PositiveIntegerField[int, int] = models.PositiveIntegerField(
        default=0, db_default=0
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
                condition=models.Q(status__in=list(LIVE_RUN_STATUSES)),
                name="harness_run_one_live_per_session",
            ),
        ]

    def __str__(self) -> str:
        """Return an operationally useful but secret-free description."""
        return f"HarnessRun({str(self.id)[:8]}, {self.status})"


class HarnessTranscriptBatch(models.Model):
    """One entry of an engine session that a release before 1.0 copied here.

    LEGACY(engine-session-copies): the session in the workspace is the original, and
    nothing reads or adds rows any more. A chat's rows go with its next turn.
    """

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
