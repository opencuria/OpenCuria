"""Push-to-start: rare and deliberate, because it always makes an iPhone vibrate."""

from __future__ import annotations

from datetime import timedelta

import pytest

from apps.notifications import policy
from apps.notifications.models import MobileDevice
from apps.notifications.proxy import DeliveryResult, ProxyMessage
from apps.notifications.repositories import NotificationRepository
from apps.notifications.services.devices import NotificationService
from tests.apps.notifications.conftest import (
    SENT,
    another_run,
    end_run,
    mark_read,
    registration,
    show_activity,
    start_run,
)

pytestmark = pytest.mark.django_db(transaction=True)


@pytest.fixture
def phone(courier, setup, device, device_keys) -> MobileDevice:
    """A phone whose user wants runs to show up while the app is closed.

    The app was last open an hour ago, and the run of ``setup`` is over.
    """
    org, user, _, session, message = setup
    phone = NotificationService().register(
        user,
        org.id,
        device.id,
        registration(device_keys, remote_start_handle="start-handle"),
    )
    end_run(message)
    mark_read(session)
    courier.run(hours=1)
    courier.proxy.send.reset_mock()
    return phone


def pushes(messages: list[ProxyMessage]) -> list[ProxyMessage]:
    return [message for message in messages if message.type != "alert"]


def test_sending_a_prompt_in_the_app_never_vibrates(
    courier, setup, device, device_keys
):
    """The app shows its own activity silently; the server only updates it."""
    org, user, _, session, message = setup
    phone = NotificationService().register(
        user,
        org.id,
        device.id,
        registration(device_keys, remote_start_handle="start-handle"),
    )
    end_run(message)
    mark_read(session)
    courier.run(minutes=5)
    sent_types = []
    for turn in range(1, 4):
        prompt = start_run(session, position=turn)
        courier.run(seconds=2)
        show_activity(phone, f"activity-{turn}")
        sent_types += [push.type for push in courier.run(minutes=2)]
        end_run(prompt)
        mark_read(session)  # The chat is open on the phone.
        sent_types += [push.type for push in courier.run(seconds=30)]
    assert "activity_start" not in sent_types
    assert "alert" not in sent_types


def test_opening_the_app_never_starts_an_activity_by_itself(
    courier, setup, phone, device_keys
):
    """Registering again and again, as the app does, stays silent."""
    org, user, _, session, _ = setup
    start_run(session)
    for _ in range(5):
        NotificationService().register(
            user,
            org.id,
            phone.id,
            registration(device_keys, remote_start_handle="start-handle"),
        )
        assert pushes(courier.run(seconds=20)) == []


def test_a_run_begun_elsewhere_starts_one_activity_after_a_while(
    courier, setup, phone, device_keys
):
    session = setup[3]
    start_run(session)
    assert pushes(courier.run(seconds=29)) == []
    (start,) = pushes(courier.run(seconds=1))
    assert (start.type, start.handle) == ("activity_start", "start-handle")
    assert start.ttl == policy.ACTIVITY_START_LIFETIME.total_seconds()
    assert start.dismissal_date is None
    snapshot = device_keys.open(start.payload)
    assert (snapshot["activeCount"], snapshot["deviceId"]) == (1, str(phone.id))
    phone.refresh_from_db()
    started_at = phone.activity_started_at

    # However long the app takes to answer, the same run starts no second one.
    assert pushes(courier.run(hours=3)) == []
    show_activity(phone, started_at=started_at)
    (update,) = pushes(courier.run())
    assert (update.type, update.handle) == ("activity_update", "activity-handle")
    phone.refresh_from_db()
    assert phone.activity_started_at == started_at


def test_a_short_run_only_alerts(courier, setup, phone):
    prompt = start_run(setup[3])
    courier.run(seconds=20)
    end_run(prompt)
    assert [push.type for push in courier.run(hours=1)] == ["alert"]


def test_without_the_users_wish_nothing_starts(courier, setup, device):
    """The app hands over its push-to-start token only when it is wanted."""
    courier.run(hours=1)
    start_run(setup[3])
    assert pushes(courier.run(hours=1)) == []


def test_earlier_apps_that_never_asked_start_nothing(
    client, courier, setup, headers, device, device_keys
):
    """They always send the handle, and then start no activity themselves."""
    fields = registration(device_keys).model_dump()
    fields.pop("remote_start_handle")
    response = client.put(
        f"/api/v1/notifications/devices/{device.id}/",
        data=fields | {"activity_start_handle": "start-handle"},
        content_type="application/json",
        **headers,
    )
    assert response.status_code == 200
    courier.run(hours=1)
    start_run(setup[3])
    assert pushes(courier.run(hours=1)) == []


def test_a_later_run_gets_its_own_start_after_an_unanswered_one(courier, setup, phone):
    """The first may be on screen all the same, so the next one waits an hour."""
    start_run(setup[3])
    assert len(pushes(courier.run(minutes=1))) == 1
    another_run(setup, "Fix tests")
    assert pushes(courier.run(minutes=59, seconds=20)) == []
    (start,) = pushes(courier.run(minutes=1))
    assert start.type == "activity_start"


@pytest.mark.parametrize("code", ["proxy_timeout", "proxy_no_answer"])
def test_a_start_that_may_have_arrived_is_not_repeated(courier, setup, phone, code):
    courier.proxy.send.return_value = DeliveryResult("retry", code, in_doubt=True)
    start_run(setup[3])
    assert len(pushes(courier.run(hours=3))) == 1


def test_a_start_that_was_refused_is_tried_again(courier, setup, phone):
    courier.proxy.send.return_value = DeliveryResult("retry", "proxy_unreachable")
    start_run(setup[3])
    assert len(pushes(courier.run(seconds=60))) > 1
    courier.proxy.send.return_value = SENT
    assert len(pushes(courier.run(minutes=5))) == 1
    phone.refresh_from_db()
    assert phone.activity_started_at is not None


def test_a_dead_push_to_start_token_is_forgotten(courier, setup, phone):
    courier.proxy.send.return_value = DeliveryResult("invalid", "proxy_410")
    start_run(setup[3])
    assert len(pushes(courier.run(hours=1))) == 1
    phone.refresh_from_db()
    assert (phone.encrypted_activity_start_handle, phone.activity_start_hash) == (
        "",
        "",
    )
    assert phone.activity_started_at is None


def test_a_swiped_away_activity_returns_for_later_runs_only(
    courier, setup, phone, device_keys
):
    org, user, _, session, _ = setup
    start_run(session)
    courier.run(minutes=1)
    show_activity(phone)
    courier.run(minutes=1)
    dismissed_at = courier.clock.time
    show_activity(phone, "", dismissed=True)
    assert pushes(courier.run(hours=2)) == []
    snapshot = NotificationService().snapshot(user, org.id, phone.id)
    assert snapshot["dismissedAt"] == dismissed_at.strftime("%Y-%m-%dT%H:%M:%SZ")

    another_run(setup, "Fix tests")
    (start,) = pushes(courier.run(minutes=1))
    assert start.type == "activity_start"
    assert device_keys.open(start.payload)["activeCount"] == 2


def test_an_activity_swiped_away_before_its_report_does_not_return(
    courier, setup, phone
):
    """The app showed it at once, but could not tell the server in time."""
    start_run(setup[3])
    courier.run(seconds=10)
    began = courier.clock.time - timedelta(seconds=5)
    show_activity(phone, "", dismissed=True, started_at=began)
    assert pushes(courier.run(hours=2)) == []
    another_run(setup, "Fix tests")
    (start,) = pushes(courier.run(minutes=1))
    assert start.type == "activity_start"


def test_an_activity_the_server_ended_holds_no_start_back(courier, setup, phone):
    """The app calls it dismissed once it opens, which may be much later."""
    prompt = start_run(setup[3])
    courier.run(minutes=1)
    began = courier.clock.time
    show_activity(phone, started_at=began)
    end_run(prompt)
    mark_read(setup[3])
    assert pushes(courier.run(minutes=5))[-1].type == "activity_end"

    another_run(setup, "Fix tests")
    courier.run(seconds=10)
    show_activity(phone, "", dismissed=True, started_at=began)
    (start,) = pushes(courier.run(minutes=1))
    assert start.type == "activity_start"


def test_an_activity_the_server_ended_says_nothing_about_a_start_sent_since(
    courier, setup, phone
):
    """The start is lost, and the app still remembers the activity before it."""
    prompt = start_run(setup[3])
    courier.run(minutes=1)
    began = courier.clock.time
    show_activity(phone, started_at=began)
    end_run(prompt)
    mark_read(setup[3])
    courier.run(minutes=5)
    another_run(setup, "Fix tests")
    assert [push.type for push in pushes(courier.run(minutes=20))] == ["activity_start"]

    show_activity(phone, "", dismissed=True, started_at=began)
    org, user, *_ = setup
    snapshot = NotificationService().snapshot(user, org.id, phone.id)
    # Nothing was swiped away: the open app shows the run itself, silently.
    assert (snapshot["activeCount"], snapshot["dismissedAt"]) == (1, None)
    assert pushes(courier.run(hours=3)) == []


def test_nothing_shown_does_not_count_while_a_start_is_on_its_way(
    courier, setup, phone
):
    """The app wakes for its token before iOS has listed the new activity."""
    start_run(setup[3])
    assert len(pushes(courier.run(minutes=1))) == 1
    phone.refresh_from_db()
    started_at = phone.activity_started_at
    show_activity(phone, "")
    phone.refresh_from_db()
    assert phone.activity_started_at == started_at

    # It never came: it is not repeated for this run, but the next one may.
    courier.run(minutes=5)
    show_activity(phone, "")
    assert pushes(courier.run(minutes=30)) == []
    # The user swiped nothing away: the app itself may show the run.
    org, user, *_ = setup
    snapshot = NotificationService().snapshot(user, org.id, phone.id)
    assert (snapshot["activeCount"], snapshot["dismissedAt"]) == (1, None)
    another_run(setup, "Fix tests")
    assert len(pushes(courier.run(minutes=1))) == 1


def test_an_activity_that_made_way_for_another_account_is_not_started_again(
    courier, setup, phone
):
    """The user switched the organization in the app while a run was going."""
    start_run(setup[3])
    show_activity(phone)
    courier.run(minutes=1)
    show_activity(phone, "")
    assert pushes(courier.run(hours=2)) == []
    another_run(setup, "Fix tests")
    (start,) = pushes(courier.run(minutes=1))
    assert start.type == "activity_start"


def test_an_activity_reported_while_a_start_is_prepared_wins(
    courier, setup, phone, monkeypatch
):
    start_run(setup[3])
    courier.run(seconds=29)
    mark = NotificationRepository.mark_activity_started

    def report_first(device, started_at):
        show_activity(phone)
        return mark(device, started_at)

    monkeypatch.setattr(
        NotificationRepository, "mark_activity_started", staticmethod(report_first)
    )
    (push,) = pushes(courier.run(seconds=1))
    assert (push.type, push.handle) == ("activity_update", "activity-handle")


@pytest.mark.parametrize("wish", ["swiped away", "turned off"])
def test_a_wish_that_comes_while_a_start_is_prepared_counts(
    courier, setup, phone, device_keys, monkeypatch, wish
):
    org, user, _, session, _ = setup
    start_run(session)
    courier.run(seconds=29)
    mark = NotificationRepository.mark_activity_started

    def wish_first(device, started_at):
        if wish == "swiped away":
            began = started_at - timedelta(seconds=5)
            show_activity(phone, "", dismissed=True, started_at=began)
        else:
            NotificationService().register(
                user,
                org.id,
                phone.id,
                registration(device_keys, live_activities_enabled=False),
            )
        return mark(device, started_at)

    monkeypatch.setattr(
        NotificationRepository, "mark_activity_started", staticmethod(wish_first)
    )
    assert pushes(courier.run(hours=1)) == []


def test_a_run_of_many_hours_moves_on_to_a_new_activity(courier, setup, phone):
    start_run(setup[3])
    courier.run(seconds=30)
    show_activity(phone)
    moved = pushes(courier.run(hours=8))
    assert [push.type for push in moved if push.type != "activity_update"] == [
        "activity_end",
        "activity_start",
    ]
    end, start = moved[-2:]
    assert end.timestamp is not None
    assert start.timestamp == end.timestamp + 1
    phone.refresh_from_db()
    assert phone.activity_started_at is not None
    assert courier.clock.time - phone.activity_started_at < timedelta(minutes=11)
