"""Persisted session todo lists."""

from __future__ import annotations

import uuid

from django.db import models

from common.models import creation_timestamp, update_timestamp, uuid_primary_key


class TodoStatus(models.TextChoices):
    """Lifecycle states of a session todo."""

    PENDING = "pending", "Pending"
    IN_PROGRESS = "in_progress", "In progress"
    COMPLETED = "completed", "Completed"
    CANCELLED = "cancelled", "Cancelled"


class Todo(models.Model):
    """One persistent todo entry of a harness session."""

    session_id: uuid.UUID
    id = uuid_primary_key()
    # The session model lives in a higher harness layer than todos.
    session: models.ForeignKey[models.Model] = models.ForeignKey(
        "harness.HarnessSession",
        on_delete=models.CASCADE,
        related_name="todos",
    )
    content: models.TextField[str, str] = models.TextField()
    status: models.CharField[str, str] = models.CharField(
        max_length=16,
        choices=TodoStatus.choices,
        default=TodoStatus.PENDING,
    )
    priority: models.CharField[str, str] = models.CharField(
        max_length=16, blank=True, default="medium"
    )
    order: models.PositiveIntegerField[int, int] = models.PositiveIntegerField(
        default=0
    )
    created_at = creation_timestamp()
    updated_at = update_timestamp()

    class Meta:
        db_table = "harness_todo"
        ordering = ["session", "order", "created_at"]

    def __str__(self) -> str:
        """Return a short representation of the todo."""
        return f"Todo({self.status}, {self.content[:32]})"
