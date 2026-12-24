"""Who may still receive pushes, checked right before each one."""

from __future__ import annotations

from datetime import timedelta

import pytest
from asgiref.sync import async_to_sync

from apps.notifications.models import MobileDevice
from apps.notifications.policy import REGISTRATION_MAX_AGE
from apps.notifications.services.sender import REVOKED, DeviceSender
from apps.organizations.models import Membership
from tests.apps.notifications.conftest import fake_proxy

pytestmark = pytest.mark.django_db(transaction=True)


def refusal(device) -> str | None:
    """Ask for the device as the worker claims it, with its user."""
    claimed = MobileDevice.objects.select_related("user").get(id=device.id)
    return async_to_sync(DeviceSender(fake_proxy()).refusal)(claimed)


def test_a_current_registration_receives(device):
    assert DeviceSender.unreachable(device) is None
    assert refusal(device) is None


def test_a_changed_password_revokes(device):
    device.user.set_password("another password")
    device.user.save()
    assert refusal(device) == REVOKED


def test_an_old_registration_expires(device):
    device.last_seen_at -= REGISTRATION_MAX_AGE + timedelta(minutes=1)
    device.save()
    assert refusal(device) == "registration_expired"


def test_a_former_member_hears_nothing(device):
    Membership.objects.filter(user=device.user).delete()
    assert refusal(device) == "registration_expired"


def test_a_signed_out_device_hears_nothing(device):
    sender = DeviceSender(fake_proxy())
    claimed = MobileDevice.objects.select_related("user").get(id=device.id)
    device.delete()
    assert async_to_sync(sender.refusal)(claimed) == "registration_expired"


def test_nothing_is_sent_without_keys_or_proxy(device, push_settings):
    device.encryption_key = ""
    assert DeviceSender.unreachable(device) == "encryption_key_missing"
    push_settings.PUSH_PROXY_URL = ""
    assert DeviceSender.unreachable(device) == "proxy_disabled"


def test_a_message_is_sealed_for_one_device(device, device_keys):
    payload = DeviceSender.seal(device, {"title": "Geheim"}, 512)
    assert "Geheim" not in payload
    assert device_keys.open(payload) == {"title": "Geheim"}
