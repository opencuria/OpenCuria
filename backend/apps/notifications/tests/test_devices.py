"""Device registration: tenancy, validation, handle retirement and limits."""

import json
import uuid
from datetime import timedelta

import pytest
from django.utils import timezone

from apps.accounts.auth_backends import DjangoJWTBackend
from apps.accounts.models import User
from apps.notifications.models import MobileDevice, PushDelivery
from apps.notifications.policy import MAX_DEVICES_PER_MEMBER
from apps.notifications.schemas import ActivityRegistrationIn, DeviceRegistrationIn
from apps.notifications.services.devices import NotificationService
from apps.organizations.models import Membership, Organization
from common.utils import decrypt_value

from .conftest import registration

pytestmark = pytest.mark.django_db


@pytest.mark.parametrize("organization", [None, "", "not-a-uuid"])
def test_invalid_organization_context_is_rejected(client, headers, organization):
    headers.pop("HTTP_X_ORGANIZATION_ID")
    if organization is not None:
        headers["HTTP_X_ORGANIZATION_ID"] = organization
    response = client.get("/api/v1/notifications/capabilities/", **headers)
    assert response.status_code == 400
    assert response.json()["code"] == "invalid_request"


def test_device_api_enforces_scope_and_never_echoes_handles(
    client, setup, headers, device_keys
):
    org, user, *_ = setup
    device_id = uuid.uuid4()
    payload = {
        "platform": "ios",
        "push_handle": "sealed-proxy-handle",
        "encryption_key": device_keys.public,
        "auth_secret": device_keys.auth_secret,
        "notifications_enabled": True,
    }
    path = f"/api/v1/notifications/devices/{device_id}/"
    assert (
        client.put(
            path, data=json.dumps(payload), content_type="application/json"
        ).status_code
        == 401
    )
    response = client.put(
        path, data=json.dumps(payload), content_type="application/json", **headers
    )
    assert response.status_code == 200
    assert set(response.json()) == {
        "id",
        "notifications_enabled",
        "live_activities_enabled",
    }
    device = MobileDevice.objects.get(id=device_id)
    assert decrypt_value(device.encrypted_push_handle) == payload["push_handle"]
    assert payload["push_handle"] not in device.encrypted_push_handle
    assert decrypt_value(device.encrypted_auth_secret) == device_keys.auth_secret
    assert device.encryption_key == device_keys.public
    outsider = User.objects.create_user(email="outsider@example.com")
    Membership.objects.create(user=outsider, organization=org)
    token = DjangoJWTBackend().generate_tokens(outsider).access_token
    other_headers = {
        **headers,
        "HTTP_AUTHORIZATION": f"Bearer {token}",
    }
    assert (
        client.put(
            path,
            data=json.dumps(payload),
            content_type="application/json",
            **other_headers,
        ).status_code
        == 404
    )
    assert client.get(f"{path}activity/", **other_headers).status_code == 404
    assert (
        client.put(
            f"{path}activity/",
            data=json.dumps({"push_handle": "h"}),
            content_type="application/json",
            **other_headers,
        ).status_code
        == 404
    )
    assert client.delete(path, **other_headers).status_code == 204
    assert MobileDevice.objects.filter(id=device_id, user=user).exists()
    assert client.delete(path, **headers).status_code == 204
    assert client.delete(path, **headers).status_code == 204


def test_removed_member_can_revoke_but_not_register(client, setup, headers, device):
    org, user, *_ = setup
    Membership.objects.filter(user=user, organization=org).delete()
    path = f"/api/v1/notifications/devices/{device.id}/"
    response = client.put(
        path,
        data=json.dumps({"platform": "ios"}),
        content_type="application/json",
        **headers,
    )
    assert response.status_code == 404
    capabilities = client.get("/api/v1/notifications/capabilities/", **headers)
    assert capabilities.status_code == 404
    assert client.delete(path, **headers).status_code == 204
    assert not MobileDevice.objects.filter(id=device.id).exists()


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
    other = User.objects.create_user(email="new-account@example.com")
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
    stranger = User.objects.create_user(email=f"{uuid.uuid4().hex}@example.com")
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
    other = User.objects.create_user(email="other-member@example.com")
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
