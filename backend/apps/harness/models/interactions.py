"""Persisted user questions asked by agents."""

from __future__ import annotations

import uuid
from typing import TYPE_CHECKING, Any

from django.db import models

from common.models import creation_timestamp, uuid_primary_key

if TYPE_CHECKING:
    from datetime import datetime


class QuestionRequestStatus(models.TextChoices):
    """Lifecycle states of a harness question request."""

    PENDING = "pending", "Pending"
    ANSWERED = "answered", "Answered"
    REJECTED = "rejected", "Rejected"
    TIMED_OUT = "timed_out", "Timed out"


class QuestionRequest(models.Model):
    """A structured question waiting for (or resolved by) user answers."""

    id = uuid_primary_key()
    organization_id: models.UUIDField[uuid.UUID, uuid.UUID] = models.UUIDField(
        help_text="Owning organization (scoping, no FK to avoid cycles).",
    )
    workspace_id: models.UUIDField[uuid.UUID | None, uuid.UUID | None] = (
        models.UUIDField(null=True, blank=True)
    )
    session_id: models.UUIDField[uuid.UUID, uuid.UUID] = models.UUIDField(
        help_text="Harness session UUID."
    )
    message_id: models.UUIDField[uuid.UUID | None, uuid.UUID | None] = models.UUIDField(
        null=True, blank=True
    )
    call_id: models.CharField[str, str] = models.CharField(
        max_length=255, blank=True, default=""
    )
    questions: models.JSONField[list[dict[str, Any]], list[dict[str, Any]]] = (
        models.JSONField(
            default=list,
            help_text="Structured question schema shown to the user.",
        )
    )
    answers: models.JSONField[list[Any], list[Any]] = models.JSONField(
        default=list,
        blank=True,
        help_text="User-provided answers (list aligned with questions).",
    )
    status: models.CharField[str, str] = models.CharField(
        max_length=16,
        choices=QuestionRequestStatus.choices,
        default=QuestionRequestStatus.PENDING,
    )
    created_at = creation_timestamp()
    resolved_at: models.DateTimeField[datetime | None, datetime | None] = (
        models.DateTimeField(null=True, blank=True)
    )

    class Meta:
        db_table = "harness_question_request"
        ordering = ["-created_at"]

    def __str__(self) -> str:
        """Return a short representation of the question request."""
        return f"QuestionRequest({self.status}, session={str(self.session_id)[:8]})"
