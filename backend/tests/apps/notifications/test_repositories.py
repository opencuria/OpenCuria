"""Tests for device persistence and the recoverable delivery outbox."""

from __future__ import annotations

import uuid
from datetime import timedelta
from typing import Any

import pytest
from django.utils import timezone

from apps.notifications.models import MobileDevice, PushDelivery
from apps.notifications.repositories import DeviceRegistration, NotificationRepository
from common.exceptions import NotFoundError

pytestmark = pytest.mark.django_db

LEASE = timedelta(minutes=1)
repo = NotificationRepository


def _registration(device: Any, **changes: Any) -> DeviceRegistration:
    values: dict[str, Any] = {
        "device_id": device.id,
        "user_id": device.user_id,
        "org_id": device.organization_id,
        "platform": "ios",
        "notifications_enabled": True,
        "live_activities_enabled": True,
        "encrypted_push_handle": device.encrypted_push_handle,
        "push_handle_hash": device.push_handle_hash,
        "encryption_key": device.encryption_key,
        "encrypted_auth_secret": device.encrypted_auth_secret,
        "auth_hash": device.auth_hash,
        **changes,
    }
    return DeviceRegistration(**values)


def _job(device: Any, key: str, **fields: Any) -> PushDelivery:
    return PushDelivery.objects.create(
        device=device, event_key=key, kind=fields.pop("kind", "alert"), **fields
    )


def test_devices_are_read_only_by_their_owner_in_their_organization(
    device: Any,
) -> None:
    """Another user or organization gets NotFoundError."""
    assert repo.device(device.id, device.user_id, device.organization_id) == device
    with pytest.raises(NotFoundError):
        repo.device(device.id, device.user_id + 1, device.organization_id)
    with pytest.raises(NotFoundError):
        repo.device(device.id, device.user_id, uuid.uuid4())
    assert repo.device_exists(device.id)
    assert repo.current_device(uuid.uuid4()) is None


def test_has_devices_needs_an_opted_in_installation(device: Any) -> None:
    """Installations without any opt-in keep delivery off."""
    assert repo.has_devices()

    MobileDevice.objects.update(
        notifications_enabled=False, live_activities_enabled=False
    )

    assert not repo.has_devices()


def test_reregistering_keeps_the_opt_in_time_and_rejects_foreign_ids(
    device: Any,
) -> None:
    """The first opt-in time survives; an id of another member is not found."""
    enabled_at = device.notifications_enabled_at

    again = repo.register(_registration(device), max_devices=5)

    assert again.notifications_enabled_at == enabled_at
    with pytest.raises(NotFoundError):
        repo.register(_registration(device, user_id=device.user_id + 1), max_devices=5)


def test_turning_notifications_off_drops_pending_alerts(device: Any) -> None:
    """Queued alerts go; activity updates and the opt-in time are cleared."""
    _job(device, "alert-1")
    _job(device, "activity-1", kind="activity")

    stored = repo.register(
        _registration(
            device, notifications_enabled=False, live_activities_enabled=False
        ),
        max_devices=5,
    )

    assert stored.notifications_enabled_at is None
    assert stored.encrypted_activity_handle == ""
    assert list(PushDelivery.objects.values_list("event_key", flat=True)) == [
        "activity-1"
    ]


def test_enqueue_is_repeat_safe(device: Any) -> None:
    """The same event and kind is queued once; a due time holds it back."""
    later = timezone.now() + timedelta(hours=1)

    repo.enqueue(device, "run:1", "alert", {"a": 1}, due_at=later)
    repo.enqueue(device, "run:1", "alert", {"a": 2})

    job = PushDelivery.objects.get()
    assert job.payload == {"a": 1}
    assert job.available_at == later


def test_claims_lease_one_job_per_device_in_due_order(device: Any) -> None:
    """A device with a leased job yields nothing until the lease ends."""
    now = timezone.now()
    first = _job(device, "first", due_at=now - timedelta(minutes=2))
    _job(device, "second", due_at=now - timedelta(minutes=1))

    claimed = repo.claim(LEASE)

    assert claimed is not None
    assert claimed.id == first.id
    assert claimed.attempts == 1
    assert claimed.claim_token is not None
    assert repo.claim(LEASE) is None

    PushDelivery.objects.filter(id=first.id).update(
        locked_until=now - timedelta(seconds=1)
    )
    reclaimed = repo.claim(LEASE)
    assert reclaimed is not None
    assert (reclaimed.id, reclaimed.attempts) == (first.id, 2)


def test_jobs_not_yet_available_are_not_claimed(device: Any) -> None:
    """available_at in the future holds a job back."""
    _job(device, "later", available_at=timezone.now() + timedelta(minutes=5))

    assert repo.claim(LEASE) is None


def test_settle_and_defer_are_fenced_by_the_claim_token(device: Any) -> None:
    """A worker whose lease expired cannot settle a job claimed again."""
    _job(device, "job")
    stale = repo.claim(LEASE)
    assert stale is not None
    PushDelivery.objects.filter(id=stale.id).update(locked_until=timezone.now())
    current = repo.claim(LEASE)
    assert current is not None

    repo.settle(stale, "sent")
    assert PushDelivery.objects.get(id=current.id).status == "pending"

    repo.defer(current, 30, code="x" * 100)
    deferred = PushDelivery.objects.get(id=current.id)
    assert (deferred.attempts, deferred.claim_token, len(deferred.error_code)) == (
        1,
        None,
        64,
    )
    assert deferred.available_at > timezone.now() + timedelta(seconds=25)


def test_reconcile_and_expiry_keep_one_job_each(device: Any) -> None:
    """Repeated reconciles and expiry refreshes replace their predecessors."""
    repo.enqueue_reconcile(device, {"n": 1})
    repo.enqueue_reconcile(device, {"n": 2})
    first_due = timezone.now() + timedelta(hours=1)
    second_due = timezone.now() + timedelta(hours=2)
    repo.schedule_expiry(device, first_due, {"e": 1})
    repo.schedule_expiry(device, second_due, {"e": 2})

    payloads = sorted(
        (job.kind, job.payload["n"] if "n" in job.payload else job.payload["e"])
        for job in PushDelivery.objects.all()
    )
    assert payloads == [("activity", 2), ("activity", 2)]

    repo.schedule_expiry(device, None, {})
    assert [job.payload for job in PushDelivery.objects.all()] == [{"n": 2}]


def test_activity_jobs_of_a_device_are_superseded_together(device: Any) -> None:
    """Due activity jobs other than the claimed one can be settled at once."""
    claimed = _job(device, "a1", kind="activity")
    other = _job(device, "a2", kind="activity")
    _job(device, "alert", kind="alert")

    due = repo.due_activity(claimed)
    repo.supersede([job_id for job_id, _ in due])

    assert [job_id for job_id, _ in due] == [other.id]
    assert PushDelivery.objects.get(id=other.id).status == "superseded"
    assert PushDelivery.objects.get(id=claimed.id).status == "pending"


def test_rejected_destinations_are_cleared_only_if_unchanged(device: Any) -> None:
    """A rotated handle survives the rejection of its predecessor."""
    started_at = timezone.now()
    repo.update_activity(device, "activity-v2", started_at)
    repo.clear_activity(device.id, "activity-v1")
    repo.clear_push_handle(device.id, "rotated-elsewhere")
    MobileDevice.objects.filter(id=device.id).update(
        encrypted_activity_start_handle="start-v2", activity_start_hash="hash"
    )
    repo.clear_activity_start(device.id, "start-v1")
    device.refresh_from_db()
    assert device.encrypted_activity_handle == "activity-v2"
    assert device.activity_started_at == started_at
    assert device.notifications_enabled
    assert device.encrypted_activity_start_handle == "start-v2"

    repo.clear_activity(device.id, "activity-v2")
    repo.clear_push_handle(device.id, device.encrypted_push_handle)
    repo.clear_activity_start(device.id, "start-v2")
    device.refresh_from_db()
    assert (device.encrypted_activity_handle, device.activity_started_at) == ("", None)
    assert (device.push_handle_hash, device.notifications_enabled) == ("", False)
    assert (device.encrypted_activity_start_handle, device.activity_start_hash) == (
        "",
        "",
    )


def test_a_sent_start_counts_only_while_no_activity_is_reported(device: Any) -> None:
    started_at = timezone.now()
    repo.mark_activity_started(device.id, started_at)
    device.refresh_from_db()
    assert device.activity_started_at == started_at

    repo.update_activity(device, "activity", started_at)
    repo.mark_activity_started(device.id, started_at + timedelta(seconds=5))
    device.refresh_from_db()
    assert device.activity_started_at == started_at


def test_activity_timestamps_only_move_forward(device: Any) -> None:
    """iOS ignores pushes that are not newer than the last one."""
    repo.stamp_activity(device.id, 100)
    repo.stamp_activity(device.id, 50)

    device.refresh_from_db()
    assert device.activity_timestamp == 100


def test_freshness_windows_and_pruning(device: Any) -> None:
    """Old registrations drop out of reads and are pruned with old deliveries."""
    repo.update_activity(device, "activity-handle", timezone.now())
    old = timezone.now() - timedelta(days=60)
    _job(device, "old")
    PushDelivery.objects.update(created_at=old)
    cutoff = timezone.now() - timedelta(days=30)

    assert repo.devices_for_owner(
        device.organization_id, device.user_id, seen_since=cutoff
    ) == [device]

    MobileDevice.objects.update(last_seen_at=old)
    assert (
        repo.devices_for_owner(
            device.organization_id, device.user_id, seen_since=cutoff
        )
        == []
    )
    repo.prune(deliveries_before=cutoff, devices_before=cutoff)
    assert not PushDelivery.objects.exists()
    assert not MobileDevice.objects.exists()
