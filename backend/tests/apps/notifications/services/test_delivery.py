"""Delivery: encryption for the device, proxy outcomes, retries and expiry."""

import asyncio
import json
import uuid
from datetime import timedelta

import pytest
from django.utils import timezone

from apps.harness.models.sessions import HarnessMessage
from apps.notifications.models import MobileDevice, PushDelivery
from apps.notifications.policy import ALERT_GRACE, ALERT_LIFETIME, CLAIM_LEASE
from apps.notifications.proxy import DeliveryResult
from apps.notifications.repositories import NotificationRepository
from apps.notifications.services.delivery import NotificationDelivery
from apps.notifications.services.devices import NotificationService
from apps.organizations.models import Membership
from tests.apps.notifications.conftest import (
    SENT,
    end_run,
    fake_proxy,
    mark_read,
    registration,
    sent,
    start_run,
)
from tests.support.rendered_logs import SECRET, rendered_logs

pytestmark = pytest.mark.django_db(transaction=True)


def queue_completion(setup):
    """Finish the run and queue its notification; return the alert job."""
    end_run(setup[4])
    return PushDelivery.objects.get()


def attempt(proxy) -> bool:
    """Attempt the next due alert; False when none is due."""

    async def run() -> bool:
        due = await NotificationDelivery(proxy).next_attempt()
        if due is None:
            return False
        await due
        return True

    return asyncio.run(run())


@pytest.fixture(autouse=True)
def no_grace(request, monkeypatch) -> None:
    """Alerts are due at once unless a test watches the clock."""
    if "clock" not in request.fixturenames:
        monkeypatch.setattr(
            "apps.notifications.services.outbox.ALERT_GRACE", timedelta()
        )


def test_alerts_are_end_to_end_encrypted_for_the_device(setup, device, device_keys):
    _, _, _, session, message = setup
    message.content = "This private response must not appear on a lock screen"
    message.save()
    queue_completion(setup)
    transport = fake_proxy()
    assert attempt(transport)
    (sent_alert,) = sent(transport)
    assert sent_alert.handle == "alert-handle"
    assert sent_alert.timestamp is None
    assert len(sent_alert.collapse_id) == 32
    lifetime = ALERT_LIFETIME.total_seconds()
    assert lifetime - 10 <= sent_alert.ttl <= lifetime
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
    assert attempt(proxy)
    (alert,) = sent(proxy)
    assert alert.handle == "android-handle"
    data = device_keys.open(alert.payload)["data"]
    assert data["sessionId"] == str(session.id)
    assert data["organizationId"] == str(org.id)


def test_transient_delivery_retries_then_acknowledges(setup, device):
    queue_completion(setup)
    transport = fake_proxy(DeliveryResult("retry", "proxy_503_provider_unavailable"))
    assert attempt(transport)
    job = PushDelivery.objects.get()
    assert job.status == "pending"
    assert job.attempts == 1
    assert job.available_at > timezone.now()
    PushDelivery.objects.filter(id=job.id).update(available_at=timezone.now())
    transport.send.return_value = SENT
    assert attempt(transport)
    job.refresh_from_db()
    assert job.status == "sent"
    assert job.attempts == 2


def test_retry_waits_as_long_as_the_proxy_asks(setup, device):
    queue_completion(setup)
    transport = fake_proxy(DeliveryResult("retry", "proxy_429_rate_limited", 300))
    before = timezone.now()
    assert attempt(transport)
    job = PushDelivery.objects.get()
    assert job.status == "pending"
    assert job.available_at >= before + timedelta(seconds=300)


def test_an_outage_delays_an_alert_but_does_not_lose_it(courier, setup, device):
    """The proxy being down for an hour used to swallow the alert."""
    courier.proxy.send.return_value = DeliveryResult("retry", "proxy_unreachable")
    job = queue_completion(setup)
    courier.run(hours=1)
    courier.proxy.send.return_value = SENT
    courier.proxy.send.reset_mock()
    courier.run(minutes=2)
    (alert,) = sent(courier.proxy)
    # The provider holds it only for what is left of its lifetime.
    assert alert.ttl <= (ALERT_LIFETIME - timedelta(hours=1)).total_seconds()
    job.refresh_from_db()
    assert job.status == "sent"


def test_an_alert_nobody_could_receive_in_time_expires(courier, setup, device):
    courier.proxy.send.return_value = DeliveryResult("retry", "proxy_429", 900)
    job = queue_completion(setup)
    courier.run(hours=5)
    job.refresh_from_db()
    assert (job.status, job.error_code) == ("expired", "proxy_429")
    # Found only after its time, e.g. when the worker was down.
    PushDelivery.objects.filter(id=job.id).update(status="pending")
    courier.proxy.send.reset_mock()
    courier.run()
    job.refresh_from_db()
    assert (job.status, job.error_code) == ("expired", "delivery_expired")
    assert not courier.proxy.send.called


def test_whoever_watches_the_run_elsewhere_is_not_alerted(courier, setup, device):
    """Every client marks the chat it shows as read when the run finishes."""
    job = queue_completion(setup)
    courier.run(seconds=ALERT_GRACE.total_seconds() - 1)
    mark_read(setup[3])
    courier.run(minutes=5)
    assert sent(courier.proxy) == []
    job.refresh_from_db()
    assert (job.status, job.error_code) == ("failed", "already_read")


def test_a_run_that_went_on_is_no_longer_announced(courier, setup, device):
    job = queue_completion(setup)
    courier.run(seconds=2)
    start_run(setup[3])
    courier.run(minutes=5)
    assert sent(courier.proxy) == []
    job.refresh_from_db()
    assert job.error_code == "run_continued"


def test_a_chat_shows_one_alert_at_a_time(courier, setup, device):
    """A chat's next alert replaces the last one on the phone."""
    queue_completion(setup)
    courier.run(minutes=1)
    end_run(start_run(setup[3]))
    courier.run(minutes=1)
    first, second = sent(courier.proxy)
    assert first.collapse_id == second.collapse_id


def test_rejected_handle_disables_only_that_destination(setup, device):
    queue_completion(setup)
    assert attempt(fake_proxy(DeliveryResult("invalid", "proxy_410_unregistered")))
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
    assert attempt(transport)
    job.refresh_from_db()
    assert (job.status, job.error_code) == ("failed", "invalid_destination")
    assert not transport.send.called


def test_membership_revocation_and_expired_jobs_never_reach_the_proxy(setup, device):
    queue_completion(setup)
    proxy = fake_proxy()
    Membership.objects.filter(user=setup[1]).delete()
    assert attempt(proxy)
    assert not proxy.send.called
    assert PushDelivery.objects.get().error_code == "registration_expired"
    PushDelivery.objects.all().update(
        status="pending", due_at=timezone.now() - ALERT_LIFETIME
    )
    assert attempt(proxy)
    assert not proxy.send.called
    assert PushDelivery.objects.get().status == "expired"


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
    assert attempt(proxy)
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
    end_run(message)
    assert attempt(proxy)
    (alert,) = sent(proxy)
    assert device_keys.open(alert.payload)["title"] == "Agent finished"


def test_unexpected_failures_retry_and_log_no_content(setup, device):
    job = queue_completion(setup)
    transport = fake_proxy()
    transport.send.side_effect = RuntimeError(f"Build feature · {SECRET}")
    with rendered_logs() as logs:
        assert attempt(transport)
    job.refresh_from_db()
    assert (job.status, job.error_code) == ("pending", "delivery_failed")
    logs.assert_secret_safe("mobile_push_delivery_failed")
    assert logs.event("mobile_push_delivery_failed")["delivery_id"] == str(job.id)
    assert "Build feature" not in logs.text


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
