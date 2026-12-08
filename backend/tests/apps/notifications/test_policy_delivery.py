"""Notification lifetimes, and how enqueue, delivery and maintenance apply them."""

from __future__ import annotations

import asyncio
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any
from unittest.mock import AsyncMock

import pytest
from django.utils import timezone

from apps.accounts.models import User
from apps.notifications import policy
from apps.notifications.models import MobileDevice, PushDelivery
from apps.notifications.proxy import DeliveryResult
from apps.notifications.services.delivery import NotificationDelivery
from apps.notifications.services.outbox import NotificationOutbox
from apps.notifications.services.worker import NotificationWorker
from apps.organizations.models import Membership, Organization

pytestmark = pytest.mark.django_db(transaction=True)


@pytest.mark.parametrize(
    ("attempts", "retry_after", "delay"),
    [
        (0, 0, 5),
        (1, 0, 5),
        (2, 0, 10),
        (3, 0, 20),
        (5, 0, 80),
        (6, 0, 120),
        (40, 0, 120),
        (2, 3, 10),
        (2, 10, 10),
        (6, 300, 300),
    ],
)
def test_retries_double_from_five_seconds_up_to_two_minutes_or_retry_after(
    attempts: int, retry_after: int, delay: int
) -> None:
    assert policy.retry_delay(attempts, retry_after) == delay


def test_registrations_and_finished_runs_age_out_from_now(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    now = timezone.now()
    earlier = now - timedelta(hours=7)
    monkeypatch.setattr(timezone, "now", lambda: now)

    assert policy.registration_cutoff(earlier) == earlier - timedelta(days=30)
    assert policy.registration_cutoff() == now - timedelta(days=30)
    assert policy.activity_cutoff(earlier) == earlier - timedelta(minutes=30)
    assert policy.activity_cutoff() == now - timedelta(minutes=30)


@pytest.mark.parametrize(
    ("finished_at", "expiry"),
    [
        (
            datetime(2026, 5, 1, 10, 0, 0, tzinfo=UTC),
            datetime(2026, 5, 1, 10, 30, 0, tzinfo=UTC),
        ),
        (
            datetime(2026, 5, 1, 10, 0, 0, 1, tzinfo=UTC),
            datetime(2026, 5, 1, 10, 30, 1, tzinfo=UTC),
        ),
        (
            datetime(2026, 5, 1, 10, 0, 59, 999_999, tzinfo=UTC),
            datetime(2026, 5, 1, 10, 31, 0, tzinfo=UTC),
        ),
    ],
)
def test_finished_runs_leave_the_activity_on_the_next_full_second(
    finished_at: datetime, expiry: datetime
) -> None:
    assert policy.activity_expiry(finished_at) == expiry


def test_registrations_are_bound_to_the_current_password() -> None:
    user = User(email="owner@example.com")
    user.set_password("first secret")
    other = User(email="other@example.com")
    other.set_password("first secret")

    bound = policy.registration_auth_hash(user)

    assert policy.registration_auth_hash(user) == bound
    assert policy.registration_auth_hash(other) != bound
    user.set_password("second secret")
    assert policy.registration_auth_hash(user) != bound


RECIPIENT_STATES = [
    ("active", True),
    ("inactive", False),
    ("membership_removed", False),
    ("other_org_membership", False),
    ("freshness_boundary", True),
    ("stale", False),
]


def change_recipient(
    user: User, device: MobileDevice, state: str, now: datetime
) -> None:
    """Change durable eligibility without updating the caller's loaded device."""
    if state == "inactive":
        User.objects.filter(id=user.id).update(is_active=False)
    elif state in {"membership_removed", "other_org_membership"}:
        Membership.objects.filter(user=user).delete()
        if state == "other_org_membership":
            other = Organization.objects.create(name="Other", slug="other")
            Membership.objects.create(user=user, organization=other)
    elif state in {"freshness_boundary", "stale"}:
        last_seen = now - policy.REGISTRATION_MAX_AGE
        if state == "stale":
            last_seen -= timedelta(microseconds=1)
        MobileDevice.objects.filter(id=device.id).update(last_seen_at=last_seen)


@pytest.mark.parametrize(("state", "eligible"), RECIPIENT_STATES)
def test_enqueue_requires_active_owner_membership_and_recent_registration(
    setup: Any,
    device: MobileDevice,
    monkeypatch: pytest.MonkeyPatch,
    state: str,
    eligible: bool,
) -> None:
    """Apply the same recipient scope to both alerts and live activities."""
    _, user, _, _, message = setup
    now = timezone.now()
    monkeypatch.setattr(timezone, "now", lambda: now)
    MobileDevice.objects.filter(id=device.id).update(encrypted_activity_handle="handle")
    change_recipient(user, device, state, now)
    message.completed_at = now
    message.save(update_fields=["completed_at"])

    NotificationOutbox().record_finished(message.id)

    kinds = set(PushDelivery.objects.values_list("kind", flat=True))
    assert kinds == ({"alert", "activity"} if eligible else set())


@pytest.mark.parametrize(("state", "eligible"), RECIPIENT_STATES)
def test_delivery_rechecks_recipient_after_enqueue(
    setup: Any,
    device: MobileDevice,
    monkeypatch: pytest.MonkeyPatch,
    state: str,
    eligible: bool,
) -> None:
    """Queued work never grants delivery to a revoked or expired recipient."""
    _, user, _, _, message = setup
    now = timezone.now()
    monkeypatch.setattr(timezone, "now", lambda: now)
    message.completed_at = now
    message.save(update_fields=["completed_at"])
    transport = AsyncMock()
    transport.send.return_value = DeliveryResult("sent")
    NotificationOutbox().record_finished(message.id)
    job = PushDelivery.objects.get(kind="alert")
    change_recipient(user, device, state, now)

    result = asyncio.run(NotificationDelivery(transport).deliver(job))

    assert result == (
        DeliveryResult("sent")
        if eligible
        else DeliveryResult("failed", "registration_expired")
    )
    assert transport.send.call_count == int(eligible)


def test_activity_without_owner_does_not_enqueue_notifications(
    setup: Any, device: MobileDevice, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An activity with no observed owner cannot select another member's devices."""
    message = setup[4]
    message.completed_at = timezone.now()
    message.save(update_fields=["completed_at"])
    outbox = NotificationOutbox()
    source = outbox.activity.message_source(message.id)
    assert source is not None
    conversation, assistant = source
    monkeypatch.setattr(
        outbox.activity,
        "message_source",
        lambda _: (replace(conversation, workspace_owner_id=None), assistant),
    )

    outbox.record_finished(message.id)

    assert not PushDelivery.objects.exists()


def test_worker_preserves_heartbeat_selection_and_retention_boundaries(
    setup: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Repair expires old rows; heartbeat uses only recent iOS activity tokens."""
    org, user, *_ = setup
    now = timezone.now()
    monkeypatch.setattr(timezone, "now", lambda: now)
    monkeypatch.setattr(
        "apps.notifications.services.worker.time.monotonic", lambda: 1000.0
    )
    monkeypatch.setattr("apps.notifications.services.outbox.time.time", lambda: 1200.0)
    devices = {}
    for name, fields in {
        "fresh": {},
        "boundary": {"last_seen_at": now - policy.REGISTRATION_MAX_AGE},
        "stale": {
            "last_seen_at": now
            - policy.REGISTRATION_MAX_AGE
            - timedelta(microseconds=1),
        },
        "android": {"platform": "android"},
        "disabled": {"live_activities_enabled": False},
        "no_handle": {"encrypted_activity_handle": ""},
    }.items():
        devices[name] = MobileDevice.objects.create(
            organization=org,
            user=user,
            **{
                "platform": "ios",
                "live_activities_enabled": True,
                "encrypted_activity_handle": "handle",
                "last_seen_at": now,
                **fields,
            },
        )
    retained = PushDelivery.objects.create(
        device=devices["fresh"], event_key="retained", kind="activity", payload={}
    )
    expired = PushDelivery.objects.create(
        device=devices["fresh"], event_key="expired", kind="activity", payload={}
    )
    PushDelivery.objects.filter(id=retained.id).update(
        created_at=now - policy.OUTBOX_RETENTION
    )
    PushDelivery.objects.filter(id=expired.id).update(
        created_at=now - policy.OUTBOX_RETENTION - timedelta(microseconds=1)
    )
    delivery = AsyncMock()
    delivery.process_one.side_effect = asyncio.CancelledError

    with pytest.raises(asyncio.CancelledError):
        asyncio.run(NotificationWorker._run(NotificationOutbox(), delivery))

    assert not MobileDevice.objects.filter(id=devices["stale"].id).exists()
    assert MobileDevice.objects.filter(id=devices["boundary"].id).exists()
    assert not PushDelivery.objects.filter(id=expired.id).exists()
    assert PushDelivery.objects.filter(id=retained.id).exists()
    heartbeats = list(PushDelivery.objects.filter(event_key="heartbeat:4"))
    assert {job.device_id for job in heartbeats} == {
        devices["fresh"].id,
        devices["boundary"].id,
    }
    assert all(
        job.kind == "activity" and job.payload == {"organization_id": str(org.id)}
        for job in heartbeats
    )
