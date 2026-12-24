"""Receive events; provider network I/O is always deferred to the outbox."""

from __future__ import annotations

import uuid

from apps.accounts.events import login_sessions_ended
from apps.harness.runs.events import assistant_run_finished, session_activity_changed
from apps.harness.sessions.events import (
    conversation_deleted,
    conversation_read,
    conversation_renamed,
)
from apps.notifications.services.outbox import NotificationOutbox


def assistant_finished(*, message_id: uuid.UUID, **_signal: object) -> None:
    """Persist idempotent terminal notifications across all harness engines."""
    NotificationOutbox().record_finished(message_id)


def session_activity(*, event: str, data: dict[str, object], **_signal: object) -> None:
    """Persist status, to-do and gate changes, including subagent gates."""
    NotificationOutbox().record_activity(event, data)


def conversation_changed(*, session_id: uuid.UUID, **_signal: object) -> None:
    """Show a read or renamed conversation as it is now."""
    NotificationOutbox().record_changed(session_id)


def conversation_deleted_by_user(
    *, organization_id: uuid.UUID, recipient_id: int, **_signal: object
) -> None:
    """Take a deleted conversation off the Live Activity."""
    NotificationOutbox().record_deleted(organization_id, recipient_id)


def signed_out(*, session_ids: list[uuid.UUID], **_signal: object) -> None:
    """Take the user's runs off phones that were signed out from elsewhere."""
    NotificationOutbox().record_signed_out(session_ids)


def connect() -> None:
    """Subscribe the outbox to run, conversation and sign-in events."""
    assistant_run_finished.connect(assistant_finished)
    session_activity_changed.connect(session_activity)
    conversation_read.connect(conversation_changed)
    conversation_renamed.connect(conversation_changed)
    conversation_deleted.connect(conversation_deleted_by_user)
    login_sessions_ended.connect(signed_out)
