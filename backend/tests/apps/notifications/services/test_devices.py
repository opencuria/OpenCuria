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
    activity_encryption,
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
        (
            {
                "platform": "android",
                "push_handle": "",
                "notifications_enabled": False,
            },
            "push handle is required",
        ),
        ({"activity_encryption_key": device_keys.public}, "needs its auth secret"),
        ({"activity_auth_secret": device_keys.auth_secret}, "needs its auth secret"),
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
    PushDelivery.objects.create(device=device, event_key="old")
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


def test_the_activitys_keys_last_as_long_as_live_activities_are_on(
    setup, device, device_keys, activity_keys
):
    org, user, *_ = setup
    service, keys = NotificationService(), activity_encryption(activity_keys)
    service.register(user, org.id, device.id, registration(device_keys, **keys))
    device.refresh_from_db()
    assert device.activity_encryption_key == activity_keys.public
    secret = device.encrypted_activity_auth_secret
    assert activity_keys.auth_secret not in secret
    assert decrypt_value(secret) == activity_keys.auth_secret

    off = registration(device_keys, live_activities_enabled=False, **keys)
    service.register(user, org.id, device.id, off)
    device.refresh_from_db()
    assert device.encryption_key
    assert not device.activity_encryption_key
    assert not device.encrypted_activity_auth_secret


def looks_due(device: MobileDevice) -> bool:
    """Whether the worker was asked to look at the device; asks it to forget."""
    due = MobileDevice.objects.filter(id=device.id, activity_due_at__isnull=False)
    return bool(due.update(activity_due_at=None))


def test_every_new_activity_gets_the_current_runs(setup, device):
    assert looks_due(device)  # Registering, for what changed meanwhile.
    show_activity(device, "first")
    assert looks_due(device)
    show_activity(device, "first")  # Unchanged: nothing to push.
    assert not looks_due(device)
    show_activity(device, "second")
    assert looks_due(device)
    device.refresh_from_db()
    assert decrypt_value(device.encrypted_activity_handle) == "second"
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
    device.refresh_from_db()
    assert device.encrypted_activity_handle == ""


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
        registration(device_keys, activity_key="", remote_start_handle="start"),
    )
    assert device.notifications_enabled
    assert not device.live_activities_enabled
    assert (device.activity_key_hash, device.encrypted_activity_start_handle) == (
        "",
        "",
    )
    with pytest.raises(ValidationError):
        registration(device_keys, activity_key="c2hvcnQ")


def test_no_activity_shown_forgets_it(setup, device):
    show_activity(device)
    looks_due(device)
    show_activity(device, "")
    device.refresh_from_db()
    assert device.encrypted_activity_handle == ""
    assert (device.activity_started_at, device.activity_dismissed_at) == (None, None)
    assert looks_due(device)
    show_activity(device, "")  # Nothing shown, nothing expected: nothing to do.
    assert not looks_due(device)


@pytest.mark.parametrize(
    ("sent_ago", "waits"),
    [(timedelta(minutes=4), True), (timedelta(minutes=5), False)],
)
def test_no_activity_shown_waits_for_a_start_that_can_still_arrive(
    clock, setup, device, sent_ago, waits
):
    started_at = clock.time - sent_ago
    MobileDevice.objects.filter(id=device.id).update(activity_started_at=started_at)
    looks_due(device)
    show_activity(device, "")
    device.refresh_from_db()
    assert (device.activity_started_at == started_at) == waits
    assert looks_due(device) != waits
    # Swiped away counts at once.
    show_activity(device, "", dismissed=True, started_at=started_at)
    device.refresh_from_db()
    assert device.activity_started_at is None


def test_the_activity_a_start_began_keeps_its_start_time(clock, setup, device):
    started_at = clock.time - timedelta(minutes=1)
    MobileDevice.objects.filter(id=device.id).update(activity_started_at=started_at)
    show_activity(device, "started")
    device.refresh_from_db()
    assert device.activity_started_at == started_at
    # Another activity replaces it: that one starts now, or when the app says.
    show_activity(device, "replaced")
    device.refresh_from_db()
    assert device.activity_started_at == clock.time
    show_activity(device, "older", started_at=started_at)
    device.refresh_from_db()
    assert device.activity_started_at == started_at
    # A phone whose clock runs ahead cannot postpone the end.
    show_activity(device, "ahead", started_at=clock.time + timedelta(hours=1))
    device.refresh_from_db()
    assert device.activity_started_at == clock.time


def test_the_phone_keeps_one_push_to_start_registration(setup, device_keys):
    """Switching organizations hands the push-to-start token to the new one."""
    _, user, *_ = setup
    service = NotificationService()
    phone = registration(device_keys, remote_start_handle="start-handle")
    first = service.register(user, setup[0].id, uuid.uuid4(), phone)
    show_activity(first)
    other = Organization.objects.create(name="Other", slug=f"o-{uuid.uuid4().hex}")
    Membership.objects.create(user=user, organization=other, role="member")
    second = service.register(user, other.id, uuid.uuid4(), phone)
    first.refresh_from_db()
    assert first.encrypted_activity_start_handle == ""
    # The activity on the screen stays the first's until the app hands it over.
    assert first.encrypted_activity_handle
    assert second.encrypted_activity_start_handle


def test_an_activity_belongs_to_the_registration_that_reported_it_last(
    setup, device, device_keys
):
    """Also without a push-to-start token, which few users hand over."""
    _, user, *_ = setup
    show_activity(device, "same-activity")
    other = Organization.objects.create(name="Other", slug=f"o-{uuid.uuid4().hex}")
    Membership.objects.create(user=user, organization=other, role="member")
    second = NotificationService().register(
        user, other.id, uuid.uuid4(), registration(device_keys)
    )
    show_activity(second, "same-activity")
    device.refresh_from_db()
    second.refresh_from_db()
    assert device.encrypted_activity_handle == ""
    assert decrypt_value(second.encrypted_activity_handle) == "same-activity"


def test_android_keeps_the_push_handle_for_live_updates_alone(setup, device_keys):
    org, user, *_ = setup
    device = NotificationService().register(
        user,
        org.id,
        uuid.uuid4(),
        registration(
            device_keys,
            platform="android",
            push_handle="android-handle",
            notifications_enabled=False,
            activity_key="",
        ),
    )
    assert device.live_activities_enabled
    assert not device.notifications_enabled
    assert decrypt_value(device.encrypted_push_handle) == "android-handle"
