"""REST contract of mobile device registration: scope, tenancy, no echoes."""

import json
import uuid

import pytest

from apps.accounts.auth_backends import DjangoJWTBackend
from apps.notifications import api as notifications_api
from apps.notifications.models import MobileDevice
from apps.organizations.models import Membership
from common.utils import decrypt_value
from tests.apps.accounts.factories import create_user
from tests.support.routes import served_by

pytestmark = pytest.mark.django_db
served = served_by(notifications_api)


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
    assert decrypt_value(device.encrypted_push_handle) == "sealed-proxy-handle"
    assert "sealed-proxy-handle" not in device.encrypted_push_handle
    assert decrypt_value(device.encrypted_auth_secret) == device_keys.auth_secret
    assert device.encryption_key == device_keys.public
    outsider = create_user("outsider@example.com")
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


def test_live_activity_registration_needs_an_opted_in_device(
    client, setup, headers, device_keys
):
    """A device without Live Activities answers 400 with a configuration code."""
    from apps.notifications.services.devices import NotificationService
    from tests.apps.notifications.conftest import registration

    org, user, *_ = setup
    device = NotificationService().register(
        user,
        org.id,
        uuid.uuid4(),
        registration(device_keys, live_activities_enabled=False),
    )
    path = f"/api/v1/notifications/devices/{device.id}/activity/"

    response = client.put(
        path,
        data=json.dumps({"push_handle": "activity-handle"}),
        content_type="application/json",
        **headers,
    )

    assert response.status_code == 400
    assert response.json() == {
        "detail": "Live Activities are disabled for this device",
        "code": "invalid_notification_configuration",
        "gaps": None,
    }


def test_registered_activity_is_reconciled_and_readable(client, headers, device):
    """An opted-in device registers its activity and reads its snapshot."""
    path = f"/api/v1/notifications/devices/{device.id}/activity/"

    response = client.put(
        path,
        data=json.dumps({"push_handle": "activity-handle"}),
        content_type="application/json",
        **headers,
    )
    snapshot = client.get(path, **headers)

    assert response.status_code == 204
    assert snapshot.status_code == 200
    stored = MobileDevice.objects.get(id=device.id)
    assert decrypt_value(stored.encrypted_activity_handle) == "activity-handle"
    assert "activity-handle" not in snapshot.content.decode()
