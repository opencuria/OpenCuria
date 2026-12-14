"""Device registration: tenancy, validation, handle retirement and limits."""

import json
import uuid
from datetime import timedelta

import pytest
from django.utils import timezone
from pydantic import ValidationError

from apps.notifications.models import MobileDevice, PushDelivery
from apps.notifications.policy import MAX_DEVICES_PER_MEMBER
from apps.notifications.schemas import ActivityRegistrationIn, DeviceRegistrationIn
from apps.notifications.services.devices import NotificationService
from apps.organizations.models import Membership, Organization
from common.exceptions import AuthenticationError
from common.utils import decrypt_value
from tests.apps.accounts.factories import create_user
from tests.apps.notifications.conftest import (
    ACTIVITY_KEY,
    registration,
    show_activity,
)

pytestmark = pytest.mark.django_db


def test_invalid_native_registrations_are_rejected(client, setup, headers, device_keys):
    valid = {
        "platform": "ios",
        "push_handle": "handle",
        "encryption_key": device_keys.public,
        "auth_secret": device_keys.auth_secret,
        "notifications_enabled": True,
    }
    for change in (
        {"platform": "web"},
        {"push_handle": "handle\nsecret"},
        {"push_handle": "h" * 8193},
        {"encryption_key": "BAAA"},
        {"encryption_key": "B" + "A" * 86},
        {"auth_secret": "c2hvcnQ"},
    ):
        response = client.put(
            f"/api/v1/notifications/devices/{uuid.uuid4()}/",
            data=json.dumps({**valid, **change}),
            content_type="application/json",
            **headers,
        )
        assert response.status_code == 422, change
    org, user, *_ = setup
    service = NotificationService()
    for change, message in (
        ({"push_handle": ""}, "push handle is required"),
        ({"encryption_key": "", "auth_secret": ""}, "encryption key is required"),
        ({"platform": "android"}, "only available on iOS"),
    ):
        with pytest.raises(ValueError, match=message):
            service.register(
                user, org.id, uuid.uuid4(), registration(device_keys, **change)
            )
    response = client.put(
        f"/api/v1/notifications/devices/{uuid.uuid4()}/",
        data=json.dumps({**valid, "push_handle": ""}),
        content_type="application/json",
        **headers,
    )
    assert response.status_code == 400
    assert response.json()["code"] == "invalid_notification_configuration"


def test_handle_rotation_and_account_switch_retire_previous_binding(
    setup, device, device_keys
):
    org, user, *_ = setup
    service = NotificationService()
    rotated = registration(device_keys, push_handle="rotated-handle")
    service.register(user, org.id, device.id, rotated)
    device.refresh_from_db()
    assert decrypt_value(device.encrypted_push_handle) == "rotated-handle"
    other = create_user("new-account@example.com")
    Membership.objects.create(user=other, organization=org)
    next_device = service.register(other, org.id, uuid.uuid4(), rotated)
    assert MobileDevice.objects.filter(id=next_device.id).exists()
    assert not MobileDevice.objects.filter(id=device.id).exists()


def test_one_phone_gets_the_pushes_of_each_organization_it_signed_in_to(
    setup, device, device_keys
):
    _org, user, *_ = setup
    second = Organization.objects.create(
        name="Second", slug=f"second-{uuid.uuid4().hex}"
    )
    Membership.objects.create(user=user, organization=second)
    service = NotificationService()
    # Same phone, same server: the proxy issued the same handle for both.
    other = service.register(user, second.id, uuid.uuid4(), registration(device_keys))
    assert MobileDevice.objects.filter(id__in=[device.id, other.id]).count() == 2
    # Another account signing in on that phone still retires both.
    stranger = create_user(f"{uuid.uuid4().hex}@example.com")
    Membership.objects.create(user=stranger, organization=second)
    service.register(stranger, second.id, uuid.uuid4(), registration(device_keys))
    assert not MobileDevice.objects.filter(id__in=[device.id, other.id]).exists()


def test_new_devices_evict_the_least_recently_seen_beyond_the_cap(
    setup, device, device_keys
):
    """One member cannot flood the shared push outbox with devices."""

    def android(keys, handle):
        return registration(
            keys, platform="android", push_handle=handle, live_activities_enabled=False
        )

    org, user, *_ = setup
    service = NotificationService()
    MobileDevice.objects.filter(id=device.id).update(
        last_seen_at=timezone.now() - timedelta(days=1)
    )
    PushDelivery.objects.create(device=device, event_key="old", kind="alert")
    other = create_user("other-member@example.com")
    Membership.objects.create(user=other, organization=org)
    others = service.register(
        other,
        org.id,
        uuid.uuid4(),
        android(device_keys, "other"),
    )

    for index in range(MAX_DEVICES_PER_MEMBER):
        service.register(
            user,
            org.id,
            uuid.uuid4(),
            android(device_keys, f"handle-{index}"),
        )

    assert MobileDevice.objects.filter(user=user).count() == MAX_DEVICES_PER_MEMBER
    assert not MobileDevice.objects.filter(id=device.id).exists()
    assert not PushDelivery.objects.filter(event_key="old").exists()
    assert MobileDevice.objects.filter(id=others.id).exists()


def test_disabling_everything_forgets_handles_and_keys(setup, device, device_keys):
    org, user, *_ = setup
    NotificationService().register(
        user,
        org.id,
        device.id,
        registration(
            device_keys,
            push_handle="",
            encryption_key="",
            auth_secret="",
            notifications_enabled=False,
            live_activities_enabled=False,
        ),
    )
    device.refresh_from_db()
    assert not device.encrypted_push_handle
    assert not device.encryption_key
    assert not device.encrypted_auth_secret


def test_repeated_activity_reports_keep_one_reconcile(setup, device):
    """Reporting new activities cannot grow the shared outbox."""
    for index in range(5):
        show_activity(device, f"handle-{index}")
    show_activity(device, "handle-4")  # Unchanged: nothing to push.
    (job,) = PushDelivery.objects.all()
    assert job.kind == "activity"
    assert job.event_key.startswith("reconcile:")
    device.refresh_from_db()
    assert decrypt_value(device.encrypted_activity_handle) == "handle-4"
    assert device.activity_started_at is not None


def test_only_the_devices_activity_key_reports_its_activity(setup, device):
    org, user, *_ = setup
    service = NotificationService()
    report = ActivityRegistrationIn(push_handle="handle")
    for device_id, key in (
        (device.id, ACTIVITY_KEY[:-1] + "A"),
        (device.id, ""),
        (uuid.uuid4(), ACTIVITY_KEY),
    ):
        with pytest.raises(AuthenticationError):
            service.register_activity(device_id, key, report)
    # Without Live Activities the device keeps no key.
    service.register(user, org.id, device.id, DeviceRegistrationIn(platform="ios"))
    with pytest.raises(AuthenticationError):
        service.register_activity(device.id, ACTIVITY_KEY, report)
    assert not PushDelivery.objects.exists()


def test_a_removed_member_cannot_report_activities(setup, device):
    org, user, *_ = setup
    Membership.objects.filter(user=user, organization=org).delete()
    with pytest.raises(AuthenticationError):
        show_activity(device)
    device.refresh_from_db()
    assert device.encrypted_activity_handle == ""


def test_live_activities_stay_off_without_an_activity_key(setup, device_keys):
    """Apps that do not report activities themselves keep their notifications."""
    org, user, *_ = setup
    device = NotificationService().register(
        user,
        org.id,
        uuid.uuid4(),
        registration(device_keys, activity_key="", activity_start_handle="start"),
    )
    assert device.notifications_enabled
    assert not device.live_activities_enabled
    assert (device.activity_key_hash, device.encrypted_activity_start_handle) == (
        "",
        "",
    )
    with pytest.raises(ValidationError):
        registration(device_keys, activity_key="c2hvcnQ")


def test_no_activity_shown_forgets_it_and_starts_the_next(setup, device):
    show_activity(device)
    PushDelivery.objects.all().delete()
    show_activity(device, "")
    device.refresh_from_db()
    assert device.encrypted_activity_handle == ""
    assert device.activity_started_at is None
    (job,) = PushDelivery.objects.all()
    assert job.event_key.startswith("reconcile:")
    PushDelivery.objects.all().delete()
    show_activity(device, "")  # Nothing shown, nothing expected: no push.
    assert not PushDelivery.objects.exists()


@pytest.mark.parametrize(
    ("sent_ago", "waits"),
    [(timedelta(minutes=1), True), (timedelta(minutes=16), False)],
)
def test_no_activity_shown_waits_for_a_start_that_can_still_arrive(
    setup, device, sent_ago, waits
):
    started_at = timezone.now() - sent_ago
    MobileDevice.objects.filter(id=device.id).update(activity_started_at=started_at)
    show_activity(device, "")
    device.refresh_from_db()
    assert (device.activity_started_at == started_at) == waits
    assert PushDelivery.objects.exists() != waits


def test_the_activity_a_start_began_keeps_its_start_time(setup, device):
    started_at = timezone.now() - timedelta(minutes=1)
    MobileDevice.objects.filter(id=device.id).update(activity_started_at=started_at)
    show_activity(device, "started")
    device.refresh_from_db()
    assert device.activity_started_at == started_at
    # Another activity replaces it: that one starts now.
    show_activity(device, "replaced")
    device.refresh_from_db()
    assert device.activity_started_at is not None
    assert device.activity_started_at > started_at
