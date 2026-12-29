"""Tests for the compare-and-set persistence of scheduled conversation messages."""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta

import pytest
from django.utils import timezone

from apps.harness.models.scheduled_messages import HarnessScheduledMessage
from apps.harness.repositories.scheduled_messages import ScheduledMessageRepository
from apps.harness.repositories.sessions import HarnessSessionRepository
from tests.support.row_locks import race_behind_lock

pytestmark = pytest.mark.django_db

Status = HarnessScheduledMessage.Status
Repo = ScheduledMessageRepository


def _new(
    session,
    send_at: datetime | None = None,
    client_message_id: uuid.UUID | None = None,
    **fields,
) -> HarnessScheduledMessage:
    message = Repo.create(
        session_id=session.id,
        created_by_id=session.workspace.created_by_id,
        prompt="Check the deploy",
        mode="plan",
        model="m",
        reasoning_effort="high",
        skill_ids=[],
        send_at=send_at or timezone.now() + timedelta(hours=1),
        client_message_id=client_message_id,
    )
    if fields:
        HarnessScheduledMessage.objects.filter(pk=message.pk).update(**fields)
        message.refresh_from_db()
    return message


def _other_session(session):
    return HarnessSessionRepository.create(
        workspace_id=session.workspace_id,
        organization_id=session.organization_id,
        title="Other",
    )


def test_messages_are_scoped_to_their_session(harness_session) -> None:
    message = _new(harness_session)
    other = _other_session(harness_session)
    assert message.status == Status.PENDING
    assert Repo.get(message.id) == message
    assert Repo.get_for_session(harness_session.id, message.id) == message
    assert Repo.get_for_session(other.id, message.id) is None
    assert Repo.list_for_session(harness_session.id) == [message]
    assert Repo.count_for_session(harness_session.id) == 1
    assert Repo.count_for_session(other.id) == 0


def test_open_messages_can_be_rescheduled_but_not_while_sending(
    harness_session,
) -> None:
    failed = _new(harness_session, status=Status.FAILED, error="boom")
    later = timezone.now() + timedelta(days=1)
    moved = Repo.update_open(harness_session.id, failed.id, send_at=later)
    assert moved is not None
    assert (moved.status, moved.error, moved.send_at) == (Status.PENDING, "", later)
    sending = _new(harness_session, status=Status.SENDING)
    assert Repo.update_open(harness_session.id, sending.id, send_at=later) is None
    other = _other_session(harness_session)
    assert Repo.update_open(other.id, failed.id, send_at=later) is None


def test_open_messages_can_be_withdrawn_once(harness_session) -> None:
    message = _new(harness_session)
    assert Repo.withdraw(harness_session.id, message.id) == message
    assert Repo.withdraw(harness_session.id, message.id) is None
    sending = _new(harness_session, status=Status.SENDING)
    assert Repo.withdraw(harness_session.id, sending.id) is None
    assert Repo.get(sending.id) is not None


def test_a_client_schedules_its_message_once(harness_session) -> None:
    chosen = uuid.uuid4()
    first = _new(harness_session, client_message_id=chosen)
    assert _new(harness_session, client_message_id=chosen) == first
    assert Repo.get_for_client(harness_session.id, chosen) == first
    other = _other_session(harness_session)
    assert Repo.get_for_client(other.id, chosen) is None
    assert Repo.get_for_client(harness_session.id, uuid.uuid4()) is None


@pytest.mark.django_db(transaction=True)
def test_requests_at_once_schedule_one_message(harness_session) -> None:
    chosen = uuid.uuid4()

    def schedule() -> uuid.UUID:
        return _new(harness_session, client_message_id=chosen).id

    stored = race_behind_lock(schedule, [schedule, schedule])
    assert stored == [HarnessScheduledMessage.objects.get().id] * 2


def test_a_claim_fences_an_open_message_once(harness_session) -> None:
    message = _new(harness_session, status=Status.FAILED, error="boom")
    now = timezone.now()
    claimed = Repo.claim(harness_session.id, message.id, now)
    assert claimed is not None
    assert (claimed.status, claimed.error, claimed.claimed_at) == (
        Status.SENDING,
        "",
        now,
    )
    assert Repo.claim(harness_session.id, message.id, now) is None


def test_due_messages_are_claimed_in_time_order_up_to_the_limit(
    harness_session,
) -> None:
    now = timezone.now()
    second = _new(harness_session, now - timedelta(minutes=1))
    first = _new(harness_session, now - timedelta(minutes=5))
    third = _new(harness_session, now - timedelta(seconds=1))
    _new(harness_session, now + timedelta(minutes=5))
    _new(harness_session, now - timedelta(minutes=9), status=Status.FAILED)
    assert [m.id for m in Repo.claim_due(now, 2)] == [first.id, second.id]
    assert [m.id for m in Repo.claim_due(now, 10)] == [third.id]
    assert Repo.claim_due(now, 10) == []


def test_only_sending_messages_fail(harness_session) -> None:
    sending = _new(harness_session, status=Status.SENDING, claimed_at=timezone.now())
    assert Repo.fail(sending.id, "Runner offline") is True
    sending.refresh_from_db()
    assert (sending.status, sending.error, sending.claimed_at) == (
        Status.FAILED,
        "Runner offline",
        None,
    )
    assert Repo.fail(sending.id, "again") is False


def test_delivered_messages_are_deleted(harness_session) -> None:
    message = _new(harness_session)
    assert Repo.delete(message.id) is True
    assert Repo.delete(message.id) is False


def test_stale_deliveries_fail_and_name_their_sessions(harness_session) -> None:
    now = timezone.now()
    other = _other_session(harness_session)
    stale = _new(
        harness_session, status=Status.SENDING, claimed_at=now - timedelta(hours=1)
    )
    _new(harness_session, status=Status.SENDING, claimed_at=now - timedelta(hours=2))
    fresh = _new(other, status=Status.SENDING, claimed_at=now)
    assert Repo.fail_stale(now - timedelta(minutes=10), "Interrupted") == [
        harness_session.id
    ]
    stale.refresh_from_db()
    fresh.refresh_from_db()
    assert (stale.status, stale.error) == (Status.FAILED, "Interrupted")
    assert fresh.status == Status.SENDING
    assert Repo.fail_stale(now - timedelta(minutes=10), "Interrupted") == []
