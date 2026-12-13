"""Per-answer provider-account snapshots and revocation state."""

from __future__ import annotations

import uuid
from typing import TYPE_CHECKING

from django.conf import settings
from django.db import models
from django.utils import timezone

from common.models import uuid_primary_key

if TYPE_CHECKING:
    from datetime import datetime

    from apps.accounts.models import User
    from apps.harness.models.sessions import HarnessMessage


class ProviderTurnMutex(models.Model):
    """A database-backed admission/revocation serialization point."""

    id: models.PositiveSmallIntegerField[int, int] = models.PositiveSmallIntegerField(
        primary_key=True, default=1, editable=False
    )

    class Meta:
        db_table = "harness_provider_turn_mutex"

    def __str__(self) -> str:
        """Return the mutex row identity."""
        return f"ProviderTurnMutex({self.id})"


class ProviderTurn(models.Model):
    """Account identity snapshot and cancellation state for one answer."""

    assistant_message_id: uuid.UUID
    initiated_by_id: int | None
    id = uuid_primary_key()
    assistant_message: models.OneToOneField[HarnessMessage] = models.OneToOneField(
        "harness.HarnessMessage",
        on_delete=models.CASCADE,
        related_name="provider_turn",
    )
    organization_id: models.UUIDField[uuid.UUID, uuid.UUID] = models.UUIDField(
        db_index=True
    )
    initiated_by: models.ForeignKey[User | None] = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="harness_provider_turns",
    )
    # Mapping provider -> ProviderConnection UUID. Missing providers are frozen
    # as absent; a later selection is never consulted during this answer.
    account_ids: models.JSONField[dict[str, str], dict[str, str]] = models.JSONField(
        default=dict, blank=True
    )
    # Providers actually resolved by this answer (including title/grounding).
    used_account_ids: models.JSONField[list[str], list[str]] = models.JSONField(
        default=list, blank=True
    )
    # Also records dependencies on related work such as title/summary tasks.
    dependency_account_ids: models.JSONField[list[str], list[str]] = models.JSONField(
        default=list, blank=True
    )
    active: models.BooleanField[bool, bool] = models.BooleanField(
        default=True, db_index=True
    )
    cancel_requested: models.BooleanField[bool, bool] = models.BooleanField(
        default=False, db_index=True
    )
    revoked_account_id: models.UUIDField[uuid.UUID | None, uuid.UUID | None] = (
        models.UUIDField(null=True, blank=True)
    )
    # Holder tokens make normal completion, startup rollback and cancellation
    # cleanup idempotent rather than relying on blind decrement counts.
    holder_tokens: models.JSONField[list[str], list[str]] = models.JSONField(
        default=list, blank=True
    )
    monitor_required: models.BooleanField[bool, bool] = models.BooleanField(
        default=False
    )
    created_at: models.DateTimeField[datetime, datetime] = models.DateTimeField(
        default=timezone.now
    )
    completed_at: models.DateTimeField[datetime | None, datetime | None] = (
        models.DateTimeField(null=True, blank=True)
    )

    class Meta:
        db_table = "harness_provider_turn"
        indexes = [
            models.Index(
                fields=["active", "cancel_requested"],
                name="harness_provider_turn_live_idx",
            ),
        ]

    def __str__(self) -> str:
        """Return a secret-free identifier for an answer snapshot."""
        return f"ProviderTurn({str(self.id)[:8]}, active={self.active})"
