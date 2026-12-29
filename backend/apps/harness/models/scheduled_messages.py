"""User messages waiting to be sent into their conversation at a chosen time."""

from __future__ import annotations

import uuid
from typing import TYPE_CHECKING

from django.conf import settings
from django.db import models

from apps.harness.models.fields import blank_text, skill_selection
from common.models import creation_timestamp, update_timestamp, uuid_primary_key

if TYPE_CHECKING:
    from datetime import datetime

    from apps.accounts.models import User
    from apps.harness.models.sessions import HarnessSession


class HarnessScheduledMessage(models.Model):
    """One message a user scheduled for a conversation.

    The row only exists until delivery: a sent message becomes a regular user
    turn (or a steer of the running turn) and its row is deleted. ``sending``
    fences concurrent deliveries; ``failed`` keeps the text and reason so the
    user can retry, reschedule or edit it.
    """

    class Status(models.TextChoices):
        PENDING = "pending", "Pending"
        SENDING = "sending", "Sending"
        FAILED = "failed", "Failed"

    session_id: uuid.UUID
    created_by_id: int
    id = uuid_primary_key()
    session: models.ForeignKey[HarnessSession] = models.ForeignKey(
        "harness.HarnessSession",
        on_delete=models.CASCADE,
        related_name="scheduled_messages",
    )
    created_by: models.ForeignKey[User] = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="harness_scheduled_messages",
    )
    prompt: models.TextField[str, str] = models.TextField()
    # Run options applied when the message starts a new turn; empty keeps the
    # session's current choice. A steer of a running turn ignores them.
    mode = blank_text(16)
    model = blank_text(255)
    reasoning_effort = blank_text(50)
    skill_ids = skill_selection()
    #: The client's own id of the message; it may repeat the request under it.
    client_message_id: models.UUIDField[uuid.UUID | None, uuid.UUID | None] = (
        models.UUIDField(null=True, blank=True)
    )
    send_at: models.DateTimeField[datetime, datetime] = models.DateTimeField()
    status: models.CharField[str, str] = models.CharField(
        max_length=16, choices=Status.choices, default=Status.PENDING
    )
    error: models.TextField[str, str] = models.TextField(blank=True, default="")
    claimed_at: models.DateTimeField[datetime | None, datetime | None] = (
        models.DateTimeField(null=True, blank=True)
    )
    created_at = creation_timestamp()
    updated_at = update_timestamp()

    class Meta:
        db_table = "harness_scheduled_message"
        ordering = ["send_at", "created_at"]
        indexes = [
            models.Index(
                fields=["status", "send_at"], name="harness_sched_msg_due_idx"
            ),
        ]
        constraints = [
            models.UniqueConstraint(
                fields=["session", "client_message_id"],
                condition=models.Q(client_message_id__isnull=False),
                name="harness_sched_msg_client",
            ),
        ]

    def __str__(self) -> str:
        """Return a prompt-free description."""
        return (
            f"HarnessScheduledMessage(session={self.session_id}, "
            f"status={self.status}, send_at={self.send_at.isoformat()})"
        )
