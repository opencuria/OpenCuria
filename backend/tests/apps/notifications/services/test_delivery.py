"""Delivery: encryption for the device, proxy outcomes, retries and expiry."""

import asyncio
import json
import uuid
from datetime import timedelta

import pytest
import structlog
from django.utils import timezone

from apps.harness.models.sessions import HarnessMessage
from apps.notifications.models import MobileDevice, PushDelivery
from apps.notifications.policy import CLAIM_LEASE, MAX_ATTEMPTS
from apps.notifications.proxy import DeliveryResult
from apps.notifications.repositories import NotificationRepository
from apps.notifications.services.delivery import NotificationDelivery
from apps.notifications.services.devices import NotificationService
from apps.notifications.services.outbox import NotificationOutbox
from apps.organizations.models import Membership
from tests.apps.notifications.conftest import fake_proxy, finish, registration, sent

pytestmark = pytest.mark.django_db(transaction=True)


def queue_completion(setup):
    """Finish the run and queue its notification; return the alert job."""
    finish(setup[4])
    NotificationOutbox().record_finished(setup[4].id)
    return PushDelivery.objects.get(kind="alert")


def test_alerts_are_end_to_end_encrypted_for_the_device(setup, device, device_keys):
    _, _, _, session, message = setup
    message.content = "This private response must not appear on a lock screen"
    message.save()
    queue_completion(setup)
    transport = fake_proxy()
    asyncio.run(NotificationDelivery(transport).process_one())
    (sent_alert,) = sent(transport)
    assert sent_alert.handle == "alert-handle"
    assert sent_alert.timestamp is None
    assert len(sent_alert.collapse_id) == 32
    assert 890 <= sent_alert.ttl <= 900
    for value in ("Build feature", "Push workspace", str(session.id), "finished"):
        assert value not in json.dumps(sent_alert.__dict__)
    plaintext = device_keys.open(sent_alert.payload)
    assert plaintext == {
        "title": "Agent finished",
        "body": "Build feature · Push workspace",
        "thread": str(session.id),
        "tag": sent_alert.collapse_id,
        "data": {
            "type": "opencuria.agent-activity",
            "deviceId": str(device.id),
            "organizationId": str(device.organization_id),
            "workspaceId": str(session.workspace_id),
            "sessionId": str(session.id),
            "phase": "completed",
        },
    }
    assert message.content not in json.dumps(plaintext)


def test_android_alert_uses_the_same_encrypted_contract(setup, device_keys):
    org, user, _, session, _ = setup
    NotificationService().register(
        user,
        org.id,
        uuid.uuid4(),
        registration(
            device_keys,
            platform="android",
            push_handle="android-handle",
            live_activities_enabled=False,
        ),
    )
    queue_completion(setup)
    proxy = fake_proxy()
    delivery = NotificationDelivery(proxy)
    asyncio.run(delivery.process_one())
    (alert,) = sent(delivery.proxy)
    assert alert.handle == "android-handle"
    data = device_keys.open(alert.payload)["data"]
    assert data["sessionId"] == str(session.id)
    assert data["organizationId"] == str(org.id)


def test_transient_delivery_retries_then_acknowledges(setup, device):
    queue_completion(setup)
    transport = fake_proxy(DeliveryResult("retry", "proxy_503_provider_unavailable"))
    delivery = NotificationDelivery(transport)
    assert asyncio.run(delivery.process_one())
    job = PushDelivery.objects.get(kind="alert")
    assert job.status == "pending"
    assert job.attempts == 1
    assert job.available_at > timezone.now()
    PushDelivery.objects.filter(id=job.id).update(available_at=timezone.now())
    transport.send.return_value = DeliveryResult("sent")
    assert asyncio.run(delivery.process_one())
    job.refresh_from_db()
    assert job.status == "sent"
    assert job.attempts == 2


def test_retry_waits_as_long_as_the_proxy_asks(setup, device):
    queue_completion(setup)
    transport = fake_proxy(DeliveryResult("retry", "proxy_429_rate_limited", 300))
    before = timezone.now()
    assert asyncio.run(NotificationDelivery(transport).process_one())
    job = PushDelivery.objects.get(kind="alert")
    assert job.status == "pending"
    assert job.available_at >= before + timedelta(seconds=300)


def test_retries_stop_at_the_attempt_limit_and_the_lifetime(setup, device):
    job = queue_completion(setup)
    PushDelivery.objects.filter(id=job.id).update(attempts=MAX_ATTEMPTS - 1)
    transport = fake_proxy(DeliveryResult("retry", "proxy_503"))
    asyncio.run(NotificationDelivery(transport).process_one())
    job.refresh_from_db()
    assert (job.status, job.attempts) == ("failed", MAX_ATTEMPTS)
    PushDelivery.objects.filter(id=job.id).update(status="pending", attempts=0)
    transport.send.return_value = DeliveryResult("retry", "proxy_429", 900)
    asyncio.run(NotificationDelivery(transport).process_one())
    job.refresh_from_db()
    # The proxy's Retry-After lands after the lifetime: give up now.
    assert (job.status, job.error_code) == ("expired", "proxy_429")


def test_late_attempts_ask_the_provider_to_keep_only_the_remaining_lifetime(
    setup, device
):
    job = queue_completion(setup)
    PushDelivery.objects.filter(id=job.id).update(
        due_at=timezone.now() - timedelta(minutes=10)
    )
    transport = fake_proxy()
    asyncio.run(NotificationDelivery(transport).process_one())
    (alert,) = sent(transport)
    assert 290 <= alert.ttl <= 300


def test_rejected_handle_disables_only_that_destination(setup, device):
    queue_completion(setup)
    delivery = NotificationDelivery(
        fake_proxy(DeliveryResult("invalid", "proxy_410_unregistered"))
    )
    asyncio.run(delivery.process_one())
    device.refresh_from_db()
    assert not device.notifications_enabled
    assert not device.encrypted_push_handle
    assert device.encryption_key


@pytest.mark.parametrize(
    ("field", "value"),
    [("encryption_key", "BAAA"), ("encrypted_auth_secret", "not-a-fernet-token")],
)
def test_undecryptable_stored_keys_fail_without_retrying(setup, device, field, value):
    job = queue_completion(setup)
    MobileDevice.objects.filter(id=device.id).update(**{field: value})
    transport = fake_proxy()
    asyncio.run(NotificationDelivery(transport).process_one())
    job.refresh_from_db()
    assert (job.status, job.error_code) == ("failed", "invalid_destination")
    assert not transport.send.called


def test_membership_revocation_and_expired_jobs_never_reach_the_proxy(setup, device):
    queue_completion(setup)
    proxy = fake_proxy()
    delivery = NotificationDelivery(proxy)
    Membership.objects.filter(user=setup[1]).delete()
    asyncio.run(delivery.process_one())
    assert not proxy.send.called
    assert PushDelivery.objects.get(kind="alert").error_code == "registration_expired"
    PushDelivery.objects.all().update(
        status="pending", due_at=timezone.now() - timedelta(minutes=16)
    )
    asyncio.run(delivery.process_one())
    assert PushDelivery.objects.get(kind="alert").status == "expired"


@pytest.mark.parametrize("revocation", ["password_change", "secret_key_rotation"])
def test_revoked_registrations_get_nothing_until_the_app_registers_again(
    setup, device, device_keys, settings, revocation
):
    org, user, _, session, _ = setup
    service = NotificationService()
    server_key = service.capabilities(user, org.id)["server_key"]
    queue_completion(setup)
    if revocation == "password_change":
        # The remedy for a lost phone: it must not decrypt anything any more.
        user.set_password("changed after the phone was lost")
        user.save()
    else:
        # A new push identity: the proxy refuses handles of the old server key.
        settings.SECRET_KEY = "rotated-secret-key"
    proxy = fake_proxy()
    delivery = NotificationDelivery(proxy)
    asyncio.run(delivery.process_one())
    assert not proxy.send.called
    assert not MobileDevice.objects.filter(id=device.id).exists()
    assert not PushDelivery.objects.exists()
    rotated = service.capabilities(user, org.id)["server_key"] != server_key
    assert rotated == (revocation == "secret_key_rotation")
    # Signed in again, the app registers again and receives the next run.
    NotificationService().register(user, org.id, device.id, registration(device_keys))
    message = HarnessMessage.objects.create(
        session=session, role="assistant", position=2
    )
    finish(message)
    NotificationOutbox().record_finished(message.id)
    asyncio.run(delivery.process_one())
    (alert,) = sent(delivery.proxy)
    assert device_keys.open(alert.payload)["title"] == "Agent finished"


def test_unexpected_failures_retry_and_log_no_content(setup, device):
    job = queue_completion(setup)
    transport = fake_proxy()
    transport.send.side_effect = RuntimeError("Build feature · Push workspace")
    with structlog.testing.capture_logs() as logs:
        asyncio.run(NotificationDelivery(transport).process_one())
    job.refresh_from_db()
    assert (job.status, job.error_code) == ("pending", "delivery_failed")
    assert logs == [
        {
            "event": "mobile_push_delivery_failed",
            "delivery_id": str(job.id),
            "error_type": "RuntimeError",
            "log_level": "error",
        }
    ]


def test_outbox_claim_recovery_and_fencing(setup, device):
    queue_completion(setup)
    first = NotificationRepository.claim(CLAIM_LEASE)
    assert first is not None
    assert NotificationRepository.claim(CLAIM_LEASE) is None
    PushDelivery.objects.filter(id=first.id).update(
        locked_until=timezone.now() - timedelta(seconds=1)
    )
    second = NotificationRepository.claim(CLAIM_LEASE)
    assert second is not None
    assert second.claim_token != first.claim_token
    NotificationRepository.settle(first, "sent")
    assert PushDelivery.objects.get(id=first.id).status == "pending"
    NotificationRepository.settle(second, "sent")
    assert PushDelivery.objects.get(id=first.id).status == "sent"
