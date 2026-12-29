"""Android: the state arrives as a silent encrypted message to the app."""

from __future__ import annotations

import uuid

import pytest

from apps.notifications import policy
from apps.notifications.models import MobileDevice
from apps.notifications.proxy import DeliveryResult
from apps.notifications.services.activities import ANDROID_ACTIVITY_TYPE
from apps.notifications.services.devices import NotificationService
from apps.notifications.services.outbox import NotificationOutbox
from tests.apps.notifications.conftest import (
    SENT,
    end_run,
    registration,
    show_activity,
    start_run,
)

pytestmark = pytest.mark.django_db(transaction=True)


@pytest.fixture
def phone(courier, setup, device_keys) -> MobileDevice:
    """An Android phone that wants Live Updates but no alerts."""
    org, user, *_ = setup
    return NotificationService().register(
        user,
        org.id,
        uuid.uuid4(),
        registration(
            device_keys,
            platform="android",
            push_handle="android-handle",
            notifications_enabled=False,
        ),
    )


def test_a_run_shows_from_start_to_end(courier, setup, phone, device_keys):
    message = setup[4]
    (running,) = courier.run()
    assert (running.type, running.handle) == ("alert", "android-handle")
    assert running.collapse_id is None
    assert running.ttl == policy.ACTIVITY_STALE.total_seconds()
    content = device_keys.open(running.payload)
    assert content["type"] == ANDROID_ACTIVITY_TYPE
    assert content["state"]["deviceId"] == str(phone.id)
    assert content["state"]["activities"][0]["phase"] == "running"

    end_run(message)
    (ended,) = courier.run(seconds=20)
    assert len(ended.payload) == len(running.payload)
    state = device_keys.open(ended.payload)["state"]
    assert (state["activeCount"], state["finishedCount"]) == (0, 0)
    assert state["activities"] == []
    phone.refresh_from_db()
    assert phone.activity_started_at is None

    # The next run shows again, without waiting: Android stays silent.
    start_run(setup[3])
    assert len(courier.run()) == 1


def test_steps_wait_longer_than_on_ios_but_phases_never_do(
    courier, setup, phone, device_keys
):
    """Android slows an app down that sends too many urgent silent messages."""
    session = setup[3]
    courier.run()
    for title in ("One", "Two"):
        session.title = title
        session.save()
        NotificationOutbox().record_changed(session.id)
        courier.run(seconds=5)
    assert courier.proxy.send.call_count == 1
    (renamed,) = courier.run(minutes=1)
    (row,) = device_keys.open(renamed.payload)["state"]["activities"]
    assert row["title"] == "Two"
    end_run(setup[4])
    assert len(courier.run(seconds=1)) == 1


def test_the_app_leaves_out_what_was_swiped_away(courier, setup, phone, device_keys):
    courier.run()
    dismissed_at = courier.clock.time
    show_activity(phone, "", dismissed=True)
    (update,) = courier.run(seconds=1)
    state = device_keys.open(update.payload)["state"]
    assert state["dismissedAt"] == dismissed_at.strftime("%Y-%m-%dT%H:%M:%SZ")


def test_a_dead_push_token_is_forgotten(courier, setup, phone):
    courier.proxy.send.return_value = DeliveryResult("invalid", "proxy_410")
    assert len(courier.run(hours=1)) == 1
    phone.refresh_from_db()
    assert phone.encrypted_push_handle == ""
    assert phone.activity_started_at is None


def test_a_dead_push_token_is_forgotten_during_a_run(courier, setup, phone):
    courier.run()
    courier.proxy.send.return_value = DeliveryResult("invalid", "proxy_410")
    end_run(setup[4])
    assert len(courier.run(hours=1)) == 1
    phone.refresh_from_db()
    assert phone.encrypted_push_handle == ""


def test_a_failed_first_message_is_repeated(courier, setup, phone):
    """Unlike on iOS a second one does no harm: it replaces the first."""
    courier.proxy.send.return_value = DeliveryResult(
        "retry", "proxy_timeout", in_doubt=True
    )
    assert len(courier.run(seconds=20)) == 3
    courier.proxy.send.return_value = SENT
    assert len(courier.run(minutes=5)) == 1
