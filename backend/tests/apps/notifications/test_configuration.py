"""PUSH_PROXY_URL is the only push setting; it decides where and whether."""

import asyncio
import importlib.util
import secrets
import uuid

import pytest
from cryptography.fernet import Fernet
from django.apps import apps
from django.core.exceptions import ImproperlyConfigured

from apps.notifications.configuration import get_push_settings
from apps.notifications.models import MobileDevice, PushDelivery
from apps.notifications.proxy import DeliveryResult
from apps.notifications.services.activities import ActivityDelivery
from apps.notifications.services.delivery import NotificationDelivery
from apps.notifications.services.devices import NotificationService
from apps.notifications.services.outbox import NotificationOutbox
from apps.organizations.models import Membership, Organization

from .conftest import PROXY_URL, fake_proxy, finish, registration


@pytest.mark.django_db
def test_capabilities_name_the_proxy_and_require_membership(client, setup, headers):
    org, user, *_ = setup
    Membership.objects.filter(user=user, organization=org).update(role="member")
    other = Organization.objects.create(name="Another tenant", slug="another-tenant")
    Membership.objects.create(user=user, organization=other, role="member")
    path = "/api/v1/notifications/capabilities/"
    expected = {
        "proxy_url": PROXY_URL,
        "server_key": get_push_settings().identity.public_key,
    }

    assert client.get(path).status_code == 401
    assert client.get(path, **headers).json() == expected
    assert (
        client.get(path, **{**headers, "HTTP_X_ORGANIZATION_ID": str(other.id)}).json()
        == expected
    )
    Membership.objects.filter(user=user, organization=other).delete()
    assert (
        client.get(
            path, **{**headers, "HTTP_X_ORGANIZATION_ID": str(other.id)}
        ).status_code
        == 404
    )


@pytest.mark.django_db
def test_empty_proxy_url_turns_mobile_push_off(client, setup, headers, settings):
    settings.PUSH_PROXY_URL = ""
    response = client.get("/api/v1/notifications/capabilities/", **headers)
    assert response.json() == {"proxy_url": None, "server_key": None}


@pytest.mark.parametrize(
    "value",
    [
        "http://push.example.com",
        "push.example.com",
        "https://push.example.com/v1",
        "https://user@push.example.com",
        "https://:secret@push.example.com",
        "https://push.example.com?x=1",
        "https://push.example.com#x",
        "http://[::2]",
        "https://push.example.com:99999",
        "ftp://push.example.com",
    ],
)
def test_invalid_proxy_urls_fail_startup(settings, value):
    settings.PUSH_PROXY_URL = value
    with pytest.raises(ImproperlyConfigured, match="PUSH_PROXY_URL"):
        apps.get_app_config("notifications").ready()


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("https://push.opencuria.dev/", "https://push.opencuria.dev"),
        ("HTTPS://Push.OpenCuria.dev", "https://push.opencuria.dev"),
        ("http://127.0.0.1:8090", "http://127.0.0.1:8090"),
        ("https://push.example.com:443", "https://push.example.com"),
        ("https://push.example.com:8443/", "https://push.example.com:8443"),
        ("http://[::1]:80", "http://[::1]"),
        ("  ", None),
    ],
)
def test_proxy_url_is_normalized(settings, value, expected):
    settings.PUSH_PROXY_URL = value
    assert get_push_settings().proxy_url == expected


def _settings_module(name: str):
    """Execute a settings module afresh, as at process start."""
    spec = importlib.util.find_spec(f"config.settings.{name}")
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_only_production_defaults_to_the_public_opencuria_proxy(monkeypatch):
    # Development servers share the public default secret key, and with it
    # one push identity anyone can derive.
    monkeypatch.delenv("PUSH_PROXY_URL", raising=False)
    for name, value in {
        "DJANGO_SECRET_KEY": secrets.token_urlsafe(48),
        "CREDENTIAL_ENCRYPTION_KEY": Fernet.generate_key().decode(),
        "MCP_OAUTH_CALLBACK_URL": "https://cp.example.com/api/v1/mcp-oauth/callback/",
        "MCP_OAUTH_FRONTEND_RETURN_URL": "https://cp.example.com/",
    }.items():
        monkeypatch.setenv(name, value)
    production = _settings_module("production")
    assert production.PUSH_PROXY_URL == "https://push.opencuria.dev"
    assert _settings_module("development").PUSH_PROXY_URL == ""
    monkeypatch.setenv("PUSH_PROXY_URL", "http://127.0.0.1:8090")
    assert _settings_module("development").PUSH_PROXY_URL == "http://127.0.0.1:8090"


@pytest.mark.django_db
def test_registration_is_refused_while_push_is_off(setup, device_keys, settings):
    org, user, *_ = setup
    settings.PUSH_PROXY_URL = ""
    with pytest.raises(ValueError, match="turned off"):
        NotificationService().register(
            user, org.id, uuid.uuid4(), registration(device_keys)
        )


@pytest.mark.django_db(transaction=True)
def test_turning_push_off_stops_queued_and_new_delivery(setup, device, settings):
    message = setup[4]
    finish(message)
    NotificationOutbox().record_finished(message.id)
    job = PushDelivery.objects.get()
    settings.PUSH_PROXY_URL = ""
    proxy = fake_proxy()
    assert asyncio.run(NotificationDelivery(proxy).deliver(job)) == (
        DeliveryResult("failed", "proxy_disabled")
    )
    proxy.send.assert_not_called()
    _, due_at = asyncio.run(ActivityDelivery(proxy).refresh(device))
    proxy.send.assert_not_called()
    assert due_at is None
    PushDelivery.objects.all().delete()
    MobileDevice.objects.filter(id=device.id).update(activity_due_at=None)
    NotificationOutbox().record_finished(message.id)
    asyncio.run(NotificationOutbox().repair())
    assert not PushDelivery.objects.exists()
    device.refresh_from_db()
    assert device.activity_due_at is None
