"""Persisted user questions asked by agents."""

from __future__ import annotations

from typing import Any

from django.db import models

from common.models import (
    blank_char,
    creation_timestamp,
    optional_timestamp,
    optional_uuid_reference,
    uuid_primary_key,
    uuid_reference,
)


class QuestionRequestStatus(models.TextChoices):
    """Lifecycle states of a harness question request."""

    PENDING = "pending", "Pending"
    ANSWERED = "answered", "Answered"
    REJECTED = "rejected", "Rejected"
    TIMED_OUT = "timed_out", "Timed out"


class QuestionRequest(models.Model):
    """A structured question waiting for (or resolved by) user answers."""

    id = uuid_primary_key()
    organization_id = uuid_reference(
        help_text="Owning organization (scoping, no FK to avoid cycles)."
    )
    workspace_id = optional_uuid_reference()
    session_id = uuid_reference(help_text="Harness session UUID.")
    message_id = optional_uuid_reference()
    call_id = blank_char(255)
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
    resolved_at = optional_timestamp()
    #: When the run that asked used the answer; an unused one survives a handover.
    consumed_at = optional_timestamp()

    class Meta:
        db_table = "harness_question_request"
        ordering = ["-created_at"]
        indexes = [
            # Every timeline and chat list asks for the few open questions among
            # all history.
            models.Index(
                fields=["session_id"],
                name="harness_question_pending_idx",
                condition=models.Q(status="pending"),
            ),
        ]

    def __str__(self) -> str:
        """Return a short representation of the question request."""
        return f"QuestionRequest({self.status}, session={str(self.session_id)[:8]})"
