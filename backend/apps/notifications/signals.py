"""Receive harness events; provider network I/O is always deferred to the outbox."""

from __future__ import annotations

import uuid
from typing import Any

from django.dispatch import receiver

from apps.harness.runs.events import assistant_run_finished, session_activity_changed
from apps.harness.sessions.events import conversation_deleted, conversation_read
from apps.notifications.services.outbox import NotificationOutbox


@receiver(assistant_run_finished)
def assistant_finished(sender: object, message_id: uuid.UUID, **kwargs: Any) -> None:
    """Persist idempotent terminal notifications across all harness engines."""
    NotificationOutbox().record_finished(message_id)


@receiver(session_activity_changed)
def session_activity(sender: object, event: str, data: dict, **kwargs: Any) -> None:
    """Persist status and permission/question changes, including subagent gates."""
    NotificationOutbox().record_activity(event, data)


@receiver(conversation_read)
def conversation_read_by_user(
    sender: object, session_id: uuid.UUID, **kwargs: Any
) -> None:
    """Take a read conversation's checked-off run off the Live Activity."""
    NotificationOutbox().record_read(session_id)


@receiver(conversation_deleted)
def conversation_deleted_by_user(
    sender: object,
    session_id: uuid.UUID,
    organization_id: uuid.UUID,
    owner_id: int,
    **kwargs: Any,
) -> None:
    """Take a deleted conversation off the Live Activity."""
    NotificationOutbox().record_deleted(session_id, organization_id, owner_id)
