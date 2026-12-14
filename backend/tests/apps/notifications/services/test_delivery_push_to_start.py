"""Push-to-start: the server starts the Live Activity while the device shows none."""

import uuid
from datetime import timedelta

import pytest
from django.utils import timezone

from apps.notifications import policy
from apps.notifications.models import MobileDevice, PushDelivery
from apps.notifications.proxy import DeliveryResult
from apps.notifications.services.delivery import NotificationDelivery
from apps.notifications.services.devices import NotificationService
from apps.notifications.services.outbox import NotificationOutbox
from apps.organizations.models import Membership, Organization
from tests.apps.notifications.conftest import (
    drain,
    fake_proxy,
    finish,
    registration,
    sent,
    show_activity,
)

pytestmark = pytest.mark.django_db(transaction=True)


def with_push_to_start(setup, device, device_keys) -> MobileDevice:
    """The app registers its push-to-start token's handle (iOS 17.2 and later)."""
    org, user, *_ = setup
    return NotificationService().register(
        user,
        org.id,
        device.id,
        registration(device_keys, activity_start_handle="start-handle"),
    )


def running(setup) -> None:
    """The harness reports the conversation busy."""
    session = setup[3]
    NotificationOutbox().record_activity(
        "harness.session_status", {"session_id": str(session.id), "status": "busy"}
    )


def test_a_going_run_starts_the_activity_and_waits_for_its_token(
    setup, device, device_keys
):
    transport = fake_proxy()
    delivery = NotificationDelivery(transport)
    device = with_push_to_start(setup, device, device_keys)
    drain(delivery)
    (start,) = sent(transport, "activity")
    assert (start.type, start.handle) == ("activity_start", "start-handle")
    assert start.dismissal_date is None
    snapshot = device_keys.open(start.payload)
    assert (snapshot["activeCount"], snapshot["deviceId"]) == (1, str(device.id))
    device.refresh_from_db()
    assert device.activity_started_at is not None
    started_at = device.activity_started_at

    # Until the app reports the new activity, no second one starts.
    running(setup)
    drain(delivery)
    assert len(sent(transport, "activity")) == 1
    assert PushDelivery.objects.filter(error_code="activity_not_shown").exists()

    show_activity(device)
    drain(delivery)
    start, update = sent(transport, "activity")
    assert (update.type, update.handle) == ("activity_update", "activity-handle")
    assert update.timestamp > start.timestamp
    device.refresh_from_db()
    assert device.activity_started_at == started_at


def test_finished_runs_alone_start_no_activity(setup, device, device_keys):
    _, _, _, session, message = setup
    finish(message)
    session.status = "idle"
    session.save()
    transport = fake_proxy()
    with_push_to_start(setup, device, device_keys)
    NotificationOutbox().record_finished(message.id)
    drain(NotificationDelivery(transport))
    assert sent(transport, "activity") == []
    assert len(sent(transport)) == 1  # The alert still goes out.


def test_a_rejected_push_to_start_token_is_forgotten(setup, device, device_keys):
    with_push_to_start(setup, device, device_keys)
    transport = fake_proxy(DeliveryResult("invalid", "proxy_410_unregistered"))
    drain(NotificationDelivery(transport))
    device.refresh_from_db()
    assert device.encrypted_activity_start_handle == ""
    assert device.activity_start_hash == ""
    assert device.activity_started_at is None


def test_an_activity_ios_ended_after_eight_hours_is_replaced(
    setup, device, device_keys
):
    device = with_push_to_start(setup, device, device_keys)
    show_activity(device)
    MobileDevice.objects.filter(id=device.id).update(
        activity_started_at=timezone.now() - policy.ACTIVITY_MAX_AGE
    )
    transport = fake_proxy()
    drain(NotificationDelivery(transport))
    (start,) = sent(transport, "activity")
    assert (start.type, start.handle) == ("activity_start", "start-handle")
    device.refresh_from_db()
    assert device.encrypted_activity_handle == ""
    assert device.activity_started_at is not None
    assert timezone.now() - device.activity_started_at < timedelta(minutes=1)


def test_an_unanswered_start_is_retried_once_ios_ended_it(setup, device, device_keys):
    device = with_push_to_start(setup, device, device_keys)
    MobileDevice.objects.filter(id=device.id).update(
        activity_started_at=timezone.now() - timedelta(hours=1)
    )
    transport = fake_proxy()
    delivery = NotificationDelivery(transport)
    drain(delivery)
    assert sent(transport, "activity") == []
    MobileDevice.objects.filter(id=device.id).update(
        activity_started_at=timezone.now() - policy.ACTIVITY_MAX_AGE
    )
    running(setup)
    drain(delivery)
    (start,) = sent(transport, "activity")
    assert start.type == "activity_start"


def test_the_phone_starts_activities_only_for_its_last_registration(
    setup, device, device_keys
):
    """Switching organizations hands the push-to-start token to the new one."""
    org, user, *_ = setup
    first = with_push_to_start(setup, device, device_keys)
    show_activity(first)
    other = Organization.objects.create(name="Other", slug=f"o-{uuid.uuid4().hex}")
    Membership.objects.create(user=user, organization=other, role="member")
    second = NotificationService().register(
        user,
        other.id,
        uuid.uuid4(),
        registration(device_keys, activity_start_handle="start-handle"),
    )
    first.refresh_from_db()
    assert first.encrypted_activity_start_handle == ""
    assert first.encrypted_activity_handle == ""
    assert second.encrypted_activity_start_handle
    assert first.organization_id == org.id
