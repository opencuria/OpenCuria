"""Tests for device persistence and the recoverable delivery outbox."""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta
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
    return PushDelivery.objects.create(device=device, event_key=key, **fields)


def _shown(device: Any, handle: str, started_at: datetime | None = None) -> None:
    repo.show_activity(
        device,
        encrypted_handle=handle,
        handle_hash=f"hash of {handle}",
        started_at=started_at or timezone.now(),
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
    """Queued alerts go; what is known of the activity and its due time too."""
    _job(device, "pending")
    _job(device, "sent", status="sent")
    _shown(device, "activity")
    repo.request_activity([device.id], timezone.now())

    stored = repo.register(
        _registration(
            device, notifications_enabled=False, live_activities_enabled=False
        ),
        max_devices=5,
    )

    assert stored.notifications_enabled_at is None
    assert stored.encrypted_activity_handle == ""
    assert (stored.activity_started_at, stored.activity_due_at) == (None, None)
    assert list(PushDelivery.objects.values_list("event_key", flat=True)) == ["sent"]


def test_enqueue_is_repeat_safe(device: Any) -> None:
    """The same event is queued once, for the time it was first due."""
    later = timezone.now() + timedelta(hours=1)

    repo.enqueue(device, "run:1", {"a": 1}, later)
    repo.enqueue(device, "run:1", {"a": 2}, timezone.now())

    job = PushDelivery.objects.get()
    assert job.payload == {"a": 1}
    assert job.available_at == job.due_at == later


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


def test_settling_is_fenced_by_the_claim_token(device: Any) -> None:
    """A worker whose lease expired cannot settle a job claimed again."""
    _job(device, "job")
    stale = repo.claim(LEASE)
    assert stale is not None
    PushDelivery.objects.filter(id=stale.id).update(locked_until=timezone.now())
    current = repo.claim(LEASE)
    assert current is not None

    repo.settle(stale, "sent")
    assert PushDelivery.objects.get(id=current.id).status == "pending"

    repo.settle(current, "pending", "x" * 100, 30)
    settled = PushDelivery.objects.get(id=current.id)
    assert (settled.claim_token, len(settled.error_code)) == (None, 64)
    assert settled.available_at > timezone.now() + timedelta(seconds=25)


def test_a_look_is_due_at_the_earliest_time_asked_for(device: Any) -> None:
    now = timezone.now()
    MobileDevice.objects.update(activity_due_at=None)
    for due_at, expected in (
        (now + timedelta(hours=1), now + timedelta(hours=1)),
        (now, now),
        (now + timedelta(minutes=1), now),
    ):
        repo.request_activity([device.id], due_at)
        device.refresh_from_db()
        assert device.activity_due_at == expected

    MobileDevice.objects.update(activity_due_at=None, live_activities_enabled=False)
    repo.request_activity([device.id], now)
    device.refresh_from_db()
    assert device.activity_due_at is None


def test_one_worker_at_a_time_looks_at_a_device(device: Any) -> None:
    """A lost worker's device comes due again when its lease ends."""
    repo.request_activity([device.id], timezone.now())
    first = repo.claim_activity(LEASE)
    assert first is not None
    repo.request_activity([device.id], timezone.now())
    assert repo.claim_activity(LEASE) is None

    past = timezone.now() - timedelta(seconds=1)
    MobileDevice.objects.update(activity_locked_until=past)
    second = repo.claim_activity(LEASE)
    assert second is not None

    # The first worker comes back late: it settles nothing.
    repo.settle_activity(first, None)
    device.refresh_from_db()
    assert device.activity_locked_until == second.activity_locked_until
    repo.settle_activity(second, None)
    device.refresh_from_db()
    assert (device.activity_locked_until, device.activity_due_at) == (None, None)


def test_a_change_during_the_claim_brings_another_look(device: Any) -> None:
    """It moves the due time before the worker has read the device."""
    repo.request_activity([device.id], timezone.now())
    claimed = repo.claim_activity(LEASE)
    assert claimed is not None
    changed_at = timezone.now()
    repo.request_activity([device.id], changed_at)
    claimed.refresh_from_db()
    repo.request_activity([device.id], timezone.now() + timedelta(seconds=1))

    repo.settle_activity(claimed, None)

    device.refresh_from_db()
    assert device.activity_locked_until is None
    assert device.activity_due_at == changed_at


@pytest.mark.parametrize("failed", [False, True])
def test_a_change_during_a_look_brings_another(device: Any, failed: bool) -> None:
    """After a failure the next attempt reads the newest state anyway."""
    later = timezone.now() + timedelta(minutes=20)
    repo.request_activity([device.id], timezone.now())
    claimed = repo.claim_activity(LEASE)
    assert claimed is not None
    changed_at = timezone.now()
    repo.request_activity([device.id], changed_at)

    repo.settle_activity(claimed, later, failed=failed)

    device.refresh_from_db()
    assert device.activity_locked_until is None
    assert device.activity_due_at == (later if failed else changed_at)
    assert device.activity_attempts == int(failed)


def test_rejected_destinations_are_cleared_only_if_unchanged(device: Any) -> None:
    """A rotated handle survives the rejection of its predecessor."""
    _shown(device, "activity-v1")
    before = repo.current_device(device.id)
    assert before is not None
    started_at = timezone.now()
    _shown(device, "activity-v2", started_at)
    repo.clear_activity(before)
    repo.record_activity_push(before, state_digest="s", phases_digest="p")
    repo.clear_push_handle(device.id, "rotated-elsewhere")
    MobileDevice.objects.filter(id=device.id).update(
        encrypted_activity_start_handle="start-v2", activity_start_hash="hash"
    )
    repo.clear_activity_start(device.id, "start-v1")
    device.refresh_from_db()
    assert device.encrypted_activity_handle == "activity-v2"
    assert device.activity_started_at == started_at
    assert device.activity_state_digest == ""
    assert device.notifications_enabled
    assert device.encrypted_activity_start_handle == "start-v2"

    repo.record_activity_push(device, state_digest="s", phases_digest="p")
    repo.clear_activity(device, activity_dismissed_at=started_at)
    repo.clear_push_handle(device.id, device.encrypted_push_handle)
    repo.clear_activity_start(device.id, "start-v2")
    device.refresh_from_db()
    assert (device.encrypted_activity_handle, device.activity_started_at) == ("", None)
    assert device.activity_state_digest == ""
    assert device.activity_dismissed_at == started_at
    assert (device.push_handle_hash, device.notifications_enabled) == ("", False)
    assert (device.encrypted_activity_start_handle, device.activity_start_hash) == (
        "",
        "",
    )


def test_a_start_counts_only_while_no_activity_is_reported(device: Any) -> None:
    started_at = timezone.now()
    assert repo.mark_activity_started(device, started_at)
    # A second worker prepared the same start: only one goes out.
    assert not repo.mark_activity_started(device, started_at)
    repo.unmark_activity_started(device, started_at)
    device.refresh_from_db()
    assert device.activity_started_at is None

    _shown(device, "activity", started_at)
    assert not repo.mark_activity_started(device, started_at + timedelta(seconds=5))
    repo.unmark_activity_started(device, started_at)
    device.refresh_from_db()
    assert device.activity_started_at == started_at


def test_a_renewed_registration_survives_its_revocation(device: Any) -> None:
    """The app registers again after a password change, maybe at the same time."""
    revoked = repo.current_device(device.id)
    assert revoked is not None
    MobileDevice.objects.filter(id=device.id).update(auth_hash="renewed")
    repo.remove_revoked(revoked)
    renewed = repo.current_device(device.id)
    assert renewed is not None
    repo.remove_revoked(renewed)
    assert repo.current_device(device.id) is None


def test_what_a_phone_shows_is_unknown_until_a_push_is_confirmed(device: Any) -> None:
    _shown(device, "activity")
    device.refresh_from_db()
    repo.record_activity_push(device, state_digest="s", phases_digest="p")
    repo.stamp_activity(device.id, int(timezone.now().timestamp()))
    device.refresh_from_db()
    assert (device.activity_state_digest, device.activity_phases_digest) == ("", "")


def test_activity_timestamps_only_move_forward(device: Any) -> None:
    """iOS ignores pushes that are not newer than the last one."""
    repo.stamp_activity(device.id, 100)
    repo.stamp_activity(device.id, 50)

    device.refresh_from_db()
    assert device.activity_timestamp == 100


def test_freshness_windows_and_pruning(device: Any) -> None:
    """Old registrations drop out of reads and are pruned with old deliveries."""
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
