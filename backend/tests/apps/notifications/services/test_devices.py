"""Device registration: tenancy, validation, handle retirement and limits."""

import json
import uuid
from datetime import timedelta

import pytest
from django.utils import timezone

from apps.notifications.models import MobileDevice, PushDelivery
from apps.notifications.policy import MAX_DEVICES_PER_MEMBER
from apps.notifications.schemas import ActivityRegistrationIn, DeviceRegistrationIn
from apps.notifications.services.devices import NotificationService
from apps.organizations.models import Membership, Organization
from common.utils import decrypt_value
from tests.apps.accounts.factories import create_user
from tests.apps.notifications.conftest import registration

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


def test_repeated_activity_registration_keeps_one_reconcile(setup, device):
    """Re-registering an activity cannot grow the shared outbox."""
    org, user, *_ = setup
    service = NotificationService()
    for index in range(5):
        service.register_activity(
            user,
            org.id,
            device.id,
            ActivityRegistrationIn(push_handle=f"handle-{index}"),
        )
    (job,) = PushDelivery.objects.all()
    assert job.kind == "activity"
    assert job.event_key.startswith("reconcile:")
    device.refresh_from_db()
    assert decrypt_value(device.encrypted_activity_handle) == "handle-4"
    service.register(user, org.id, device.id, DeviceRegistrationIn(platform="ios"))
    with pytest.raises(ValueError, match="disabled"):
        service.register_activity(
            user,
            org.id,
            device.id,
            ActivityRegistrationIn(push_handle="handle"),
        )
