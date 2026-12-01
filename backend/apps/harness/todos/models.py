"""Persisted session todo lists."""

from __future__ import annotations

import uuid

from django.db import models


class TodoStatus(models.TextChoices):
    """Lifecycle states of a session todo."""

    PENDING = "pending", "Pending"
    IN_PROGRESS = "in_progress", "In progress"
    COMPLETED = "completed", "Completed"
    CANCELLED = "cancelled", "Cancelled"


class Todo(models.Model):
    """One persistent todo entry of a harness session."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    session = models.ForeignKey(
        "harness.HarnessSession",
        on_delete=models.CASCADE,
        related_name="todos",
    )
    content = models.TextField()
    status = models.CharField(
        max_length=16,
        choices=TodoStatus.choices,
        default=TodoStatus.PENDING,
    )
    priority = models.CharField(max_length=16, blank=True, default="medium")
    order = models.PositiveIntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "harness_todo"
        ordering = ["session", "order", "created_at"]

    def __str__(self) -> str:
        """Return a short representation of the todo."""
        return f"Todo({self.status}, {self.content[:32]})"
