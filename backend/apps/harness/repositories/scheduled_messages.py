"""ORM access for scheduled conversation messages.

Status changes are compare-and-set updates, so a message is delivered at most
once even when the scheduler and a "send now" request race for it.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import NotRequired, TypedDict, Unpack

from django.utils import timezone

from apps.harness.models.scheduled_messages import HarnessScheduledMessage

Status = HarnessScheduledMessage.Status

#: States the owner may still edit, reschedule, withdraw or send now.
OPEN_STATUSES = (Status.PENDING, Status.FAILED)


class RunOptions(TypedDict):
    """How the run of a message is started (all keys required)."""

    #: Agent mode of the run, "" keeps the chat's (required).
    mode: str
    #: Model of the run, "" keeps the chat's (required).
    model: str
    #: Reasoning effort of the run, "" keeps the chat's (required).
    reasoning_effort: str
    #: Skills of the run, empty keeps the chat's (required).
    skill_ids: list[str]


class NewScheduledMessage(RunOptions):
    """A pending message and the run options it is sent with (all keys required)."""

    #: Chat the message is sent to (required).
    session_id: uuid.UUID
    #: User who scheduled it (required).
    created_by_id: int
    #: Message text (required).
    prompt: str
    #: When to send it (required).
    send_at: datetime
    #: The client's own id of the message, if it gave one (required).
    client_message_id: uuid.UUID | None


class ScheduledMessageChanges(TypedDict):
    """What may change while a message waits."""

    #: When to send it (required).
    send_at: datetime
    #: Agent mode of the run, "" keeps the chat's (absent: unchanged).
    mode: NotRequired[str]
    #: Model of the run, "" keeps the chat's (absent: unchanged).
    model: NotRequired[str]
    #: Reasoning effort of the run, "" keeps the chat's (absent: unchanged).
    reasoning_effort: NotRequired[str]
    #: Skills of the run, empty keeps the chat's (absent: unchanged).
    skill_ids: NotRequired[list[str]]


class ScheduledMessageRepository:
    """Persist scheduled messages; no business rules."""

    @staticmethod
    def create(**fields: Unpack[NewScheduledMessage]) -> HarnessScheduledMessage:
        """Insert one pending message; a client's message is there once."""
        session_id, chosen = fields["session_id"], fields["client_message_id"]
        if chosen is None:
            return HarnessScheduledMessage.objects.create(**fields)
        while True:
            # Of two requests at once one is stored; the other finds it.
            HarnessScheduledMessage.objects.bulk_create(
                [HarnessScheduledMessage(**fields)], ignore_conflicts=True
            )
            row = ScheduledMessageRepository.get_for_client(session_id, chosen)
            if row is not None:
                return row

    @staticmethod
    def get_for_client(
        session_id: uuid.UUID, client_message_id: uuid.UUID
    ) -> HarnessScheduledMessage | None:
        """Return the message a client scheduled under its own id."""
        return HarnessScheduledMessage.objects.filter(
            session_id=session_id, client_message_id=client_message_id
        ).first()

    @staticmethod
    def get(message_id: uuid.UUID) -> HarnessScheduledMessage | None:
        """Return a message by id, or ``None``."""
        return HarnessScheduledMessage.objects.filter(pk=message_id).first()

    @staticmethod
    def get_for_session(
        session_id: uuid.UUID, message_id: uuid.UUID
    ) -> HarnessScheduledMessage | None:
        """Return a message only when it belongs to *session_id*."""
        return HarnessScheduledMessage.objects.filter(
            pk=message_id, session_id=session_id
        ).first()

    @staticmethod
    def list_for_session(session_id: uuid.UUID) -> list[HarnessScheduledMessage]:
        """Return a session's messages, earliest first."""
        return list(HarnessScheduledMessage.objects.filter(session_id=session_id))

    @staticmethod
    def count_for_session(session_id: uuid.UUID) -> int:
        """Count every message still waiting for delivery or a decision."""
        return HarnessScheduledMessage.objects.filter(session_id=session_id).count()

    @staticmethod
    def update_open(
        session_id: uuid.UUID,
        message_id: uuid.UUID,
        **fields: Unpack[ScheduledMessageChanges],
    ) -> HarnessScheduledMessage | None:
        """Change an open message, pending from then on; ``None`` while it is sent."""
        updated = HarnessScheduledMessage.objects.filter(
            pk=message_id, session_id=session_id, status__in=OPEN_STATUSES
        ).update(
            **fields,
            status=Status.PENDING,
            error="",
            claimed_at=None,
            updated_at=timezone.now(),
        )
        return ScheduledMessageRepository.get(message_id) if updated else None

    @staticmethod
    def withdraw(
        session_id: uuid.UUID, message_id: uuid.UUID
    ) -> HarnessScheduledMessage | None:
        """Delete an open message and return it; ``None`` while it is being sent."""
        row = HarnessScheduledMessage.objects.filter(
            pk=message_id, session_id=session_id, status__in=OPEN_STATUSES
        ).first()
        if row is None:
            return None
        deleted, _ = HarnessScheduledMessage.objects.filter(
            pk=row.pk, status__in=OPEN_STATUSES
        ).delete()
        return row if deleted else None

    @staticmethod
    def claim(
        session_id: uuid.UUID, message_id: uuid.UUID, now: datetime
    ) -> HarnessScheduledMessage | None:
        """Fence an open message for immediate delivery."""
        updated = HarnessScheduledMessage.objects.filter(
            pk=message_id, session_id=session_id, status__in=OPEN_STATUSES
        ).update(status=Status.SENDING, error="", claimed_at=now, updated_at=now)
        return ScheduledMessageRepository.get(message_id) if updated else None

    @staticmethod
    def claim_due(now: datetime, limit: int) -> list[HarnessScheduledMessage]:
        """Fence up to *limit* pending messages whose time has come."""
        due = list(
            HarnessScheduledMessage.objects.filter(
                status=Status.PENDING, send_at__lte=now
            )
            .order_by("send_at", "created_at")
            .values_list("pk", flat=True)[:limit]
        )
        claimed = [
            pk
            for pk in due
            if HarnessScheduledMessage.objects.filter(
                pk=pk, status=Status.PENDING
            ).update(status=Status.SENDING, claimed_at=now, updated_at=now)
        ]
        return list(
            HarnessScheduledMessage.objects.filter(pk__in=claimed)
            .select_related("session")
            .order_by("send_at", "created_at")
        )

    @staticmethod
    def fail(message_id: uuid.UUID, error: str) -> bool:
        """Record why a fenced delivery did not happen."""
        return bool(
            HarnessScheduledMessage.objects.filter(
                pk=message_id, status=Status.SENDING
            ).update(
                status=Status.FAILED,
                error=error,
                claimed_at=None,
                updated_at=timezone.now(),
            )
        )

    @staticmethod
    def give_back(message_id: uuid.UUID) -> bool:
        """Let a fenced message wait again: its delivery did not begin."""
        return bool(
            HarnessScheduledMessage.objects.filter(
                pk=message_id, status=Status.SENDING
            ).update(status=Status.PENDING, claimed_at=None, updated_at=timezone.now())
        )

    @staticmethod
    def delete(message_id: uuid.UUID) -> bool:
        """Remove a delivered message."""
        deleted, _ = HarnessScheduledMessage.objects.filter(pk=message_id).delete()
        return deleted > 0

    @staticmethod
    def fail_stale(before: datetime, error: str) -> list[uuid.UUID]:
        """Fail deliveries fenced before *before*; return their sessions."""
        stale = HarnessScheduledMessage.objects.filter(
            status=Status.SENDING, claimed_at__lt=before
        )
        # Without the default ordering, DISTINCT applies to the session alone.
        session_ids = list(
            stale.order_by().values_list("session_id", flat=True).distinct()
        )
        if session_ids:
            stale.update(
                status=Status.FAILED,
                error=error,
                claimed_at=None,
                updated_at=timezone.now(),
            )
        return session_ids
