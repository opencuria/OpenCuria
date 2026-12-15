"""Receive harness events; provider network I/O is always deferred to the outbox."""

from __future__ import annotations

import uuid

from apps.harness.runs.events import assistant_run_finished, session_activity_changed
from apps.harness.sessions.events import conversation_deleted, conversation_read
from apps.notifications.services.outbox import NotificationOutbox


def assistant_finished(*, message_id: uuid.UUID, **_signal: object) -> None:
    """Persist idempotent terminal notifications across all harness engines."""
    NotificationOutbox().record_finished(message_id)


def session_activity(*, event: str, data: dict[str, object], **_signal: object) -> None:
    """Persist status and permission/question changes, including subagent gates."""
    NotificationOutbox().record_activity(event, data)


def conversation_read_by_user(*, session_id: uuid.UUID, **_signal: object) -> None:
    """Take a read conversation's checked-off run off the Live Activity."""
    NotificationOutbox().record_read(session_id)


def conversation_deleted_by_user(
    *,
    session_id: uuid.UUID,
    organization_id: uuid.UUID,
    recipient_id: int,
    **_signal: object,
) -> None:
    """Take a deleted conversation off the Live Activity."""
    NotificationOutbox().record_deleted(session_id, organization_id, recipient_id)


def connect() -> None:
    """Subscribe the outbox to harness run and conversation events."""
    assistant_run_finished.connect(assistant_finished)
    session_activity_changed.connect(session_activity)
    conversation_read.connect(conversation_read_by_user)
    conversation_deleted.connect(conversation_deleted_by_user)
