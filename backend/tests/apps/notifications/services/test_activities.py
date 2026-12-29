"""A shown Live Activity follows the user's runs from start to end."""

from __future__ import annotations

import asyncio
import uuid
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock

import pytest
from cryptography.exceptions import InvalidTag
from django.utils import timezone

from apps.accounts.auth_backends import DjangoJWTBackend
from apps.accounts.models import LoginSession
from apps.accounts.services.account import AccountService
from apps.accounts.services.sessions import LoginSessionService
from apps.harness.mcp_client.session_host import session_hosts
from apps.harness.models.interactions import QuestionRequest
from apps.harness.models.sessions import HarnessSession
from apps.harness.services import HarnessService
from apps.harness.todos.models import Todo
from apps.notifications import policy
from apps.notifications.models import MobileDevice
from apps.notifications.proxy import DeliveryResult, ProxyMessage
from apps.notifications.services.activity_plan import is_shown
from apps.notifications.services.devices import NotificationService
from apps.notifications.services.outbox import NotificationOutbox
from apps.organizations.models import Membership, Organization
from common import realtime
from common.utils import decrypt_value
from tests.apps.notifications.conftest import (
    SENT,
    DeviceKeys,
    activity_encryption,
    another_run,
    end_run,
    mark_read,
    registration,
    show_activity,
    start_run,
)
from tests.support.rendered_logs import SECRET, rendered_logs

pytestmark = pytest.mark.django_db(transaction=True)

RETRY = DeliveryResult("retry", "proxy_503_provider_unavailable")
IN_DOUBT = DeliveryResult("retry", "proxy_503_provider_unavailable", in_doubt=True)


@pytest.fixture
def shown(courier, setup, device) -> MobileDevice:
    """The app shows an activity for the going run, and it is up to date."""
    show_activity(device)
    courier.run()
    return device


def pushes(messages: list[ProxyMessage]) -> list[ProxyMessage]:
    """The Live Activity pushes among *messages*."""
    return [message for message in messages if message.type != "alert"]


def phases(message: ProxyMessage, keys: DeviceKeys) -> list[tuple[str, str]]:
    """What a push shows: title and phase of each row."""
    rows = keys.open(message.payload)["activities"]
    return [(row["title"], row["phase"]) for row in rows]


def rename(session: HarnessSession, title: str) -> None:
    HarnessSession.objects.filter(id=session.id).update(title=title)
    NotificationOutbox().record_changed(session.id)


@pytest.mark.parametrize("ahead", [0, 30, 300])
def test_no_push_is_older_than_the_activity_on_the_phones_clock(
    courier, setup, device, ahead
):
    """iOS would ignore it, and the phone keep showing what the app read."""
    began = courier.clock.time + timedelta(seconds=ahead)
    show_activity(device, started_at=began)
    end_run(setup[4], "error", "Invalid API key")
    assert pushes(courier.run()) == []
    (failed,) = pushes(courier.run(seconds=ahead + 1))
    assert failed.type == "activity_update"
    assert failed.timestamp > began.timestamp()


def test_a_phone_clock_far_ahead_does_not_silence_the_activity(courier, device):
    show_activity(device, started_at=courier.clock.time + timedelta(days=1))
    assert pushes(courier.run(minutes=59)) == []
    assert len(pushes(courier.run(minutes=2))) == 1


def test_the_activity_follows_a_run_until_nobody_needs_it(
    courier, setup, device, device_keys
):
    message = setup[4]
    show_activity(device)
    (running,) = pushes(courier.run())
    assert (running.type, running.handle) == ("activity_update", "activity-handle")
    assert phases(running, device_keys) == [("Build feature", "running")]

    courier.run(minutes=5)
    end_run(message, "error", "Invalid API key")
    (failed,) = pushes(courier.run(minutes=1))
    assert failed.type == "activity_update"
    assert failed.urgent
    assert failed.dismissal_date is None
    assert phases(failed, device_keys) == [("Build feature", "error")]
    snapshot = device_keys.open(failed.payload)
    assert (snapshot["activeCount"], snapshot["finishedCount"]) == (0, 1)

    # Nobody opens the chat: checked off for half an hour, then gone.
    assert pushes(courier.run(minutes=28)) == []
    (ended,) = pushes(courier.run(minutes=2))
    assert ended.type == "activity_end"
    assert ended.dismissal_date == ended.timestamp
    assert ended.timestamp == int(
        (message.completed_at + policy.ACTIVITY_RETENTION).timestamp()
    )
    assert device_keys.open(ended.payload)["activities"] == []
    assert len(running.payload) == len(failed.payload) == len(ended.payload)
    assert pushes(courier.run(hours=12)) == []
    device.refresh_from_db()
    assert (device.encrypted_activity_handle, device.activity_started_at) == ("", None)


def test_a_follow_up_prompt_updates_the_activity_instead_of_starting_another(
    courier, setup, shown, device_keys
):
    """Reading an answer ended the activity, so that each prompt began a new one."""
    _, _, _, session, message = setup
    courier.run(minutes=1)
    end_run(message)
    courier.run(seconds=10)
    mark_read(session)
    # The only run stays checked off a little longer ...
    assert pushes(courier.run(minutes=2)) == []
    start_run(session)
    (running,) = pushes(courier.run())
    assert running.type == "activity_update"
    assert running.urgent
    assert phases(running, device_keys) == [("Build feature", "running")]


def test_the_app_may_show_a_run_before_the_server_has_it(
    courier, setup, device, device_keys
):
    """The app starts the activity on sending, and the two requests race."""
    _, _, _, session, message = setup
    end_run(message)
    mark_read(session)
    courier.run(minutes=5)
    show_activity(device)
    assert pushes(courier.run(seconds=5)) == []
    start_run(session)
    (running,) = pushes(courier.run(seconds=20))
    assert running.type == "activity_update"
    assert phases(running, device_keys) == [("Build feature", "running")]


def test_an_activity_for_a_message_that_never_arrived_leaves_soon(
    courier, setup, device
):
    _, _, _, session, message = setup
    end_run(message)
    mark_read(session)
    courier.run(minutes=5)
    show_activity(device)
    assert pushes(courier.run(seconds=14)) == []
    assert [push.type for push in pushes(courier.run(seconds=1))] == ["activity_end"]


def test_a_read_run_leaves_once_no_prompt_follows(courier, setup, shown):
    _, _, _, session, message = setup
    courier.run(minutes=1)
    end_run(message)
    courier.run(seconds=10)
    mark_read(session)
    assert pushes(courier.run(minutes=2, seconds=59)) == []
    (ended,) = pushes(courier.run(seconds=1))
    assert ended.type == "activity_end"


def test_a_run_read_in_the_app_stays_as_long(courier, setup, shown):
    """The app shows what the API answers: it must not end the activity early."""
    org, user, _, session, message = setup
    service = NotificationService()
    end_run(message)
    courier.run(seconds=10)
    mark_read(session)
    assert service.snapshot(user, org.id, shown.id)["finishedCount"] == 1
    courier.run(minutes=3)
    assert service.snapshot(user, org.id, shown.id)["finishedCount"] == 0


def test_reading_one_chat_leaves_the_others(courier, setup, shown, device_keys):
    _, _, _, session, message = setup
    _, other_message = another_run(setup, "Fix tests")
    courier.run(minutes=1)
    end_run(message)
    end_run(other_message, "aborted", "aborted by user")
    courier.run(minutes=1)
    mark_read(session)
    (update,) = pushes(courier.run(seconds=1))
    assert update.type == "activity_update"
    assert phases(update, device_keys) == [("Fix tests", "interrupted")]


def test_a_chat_that_left_does_not_return_when_the_next_is_read(
    courier, setup, shown, device_keys
):
    """Only the last one stays a little longer."""
    _, _, _, session, message = setup
    other, other_message = another_run(setup, "Fix tests")
    courier.run(minutes=1)
    end_run(message)
    end_run(other_message)
    courier.run(minutes=1)
    mark_read(session)
    (first_read,) = pushes(courier.run(seconds=30))
    mark_read(other)
    # Unread or read a moment ago, "Fix tests" looks the same.
    assert pushes(courier.run(minutes=2, seconds=59)) == []
    assert phases(first_read, device_keys) == [("Fix tests", "completed")]
    (ended,) = pushes(courier.run(seconds=1))
    assert ended.type == "activity_end"


def test_each_finished_run_leaves_in_its_own_time_also_without_a_row(
    courier, setup, shown, device_keys
):
    message = setup[4]
    end_run(message)
    for index in range(3):
        courier.run(minutes=1)
        end_run(another_run(setup, f"Run {index}")[1])
    (*_, crowded) = pushes(courier.run(minutes=1))
    snapshot = device_keys.open(crowded.payload)
    assert snapshot["finishedCount"] == 4
    assert "Build feature" not in dict(phases(crowded, device_keys))

    # The oldest run has no row, but the count changes when it leaves.
    counts = [
        device_keys.open(push.payload)["finishedCount"]
        for push in pushes(courier.run(minutes=30))
    ]
    assert counts == [3, 2, 1, 0]


def test_a_waiting_run_and_its_answer_reach_the_phone_at_once(
    courier, setup, shown, device_keys
):
    org, _, workspace, session, _ = setup
    question = QuestionRequest.objects.create(
        organization_id=org.id, workspace_id=workspace.id, session_id=session.id
    )
    event = {"session_id": str(session.id), "request_id": str(question.id)}
    courier.run(seconds=1)
    NotificationOutbox().record_activity("harness.question_required", event)
    (waiting,) = pushes(courier.run())
    question.status = "answered"
    question.save()
    courier.run(seconds=1)
    NotificationOutbox().record_activity(
        "harness.question_required", {**event, "status": "answered"}
    )
    (answered,) = pushes(courier.run())
    assert (waiting.urgent, answered.urgent) == (True, True)
    assert phases(waiting, device_keys) == [("Build feature", "waiting_for_input")]
    assert phases(answered, device_keys) == [("Build feature", "running")]


def test_titles_and_steps_come_bundled_at_low_priority(
    courier, setup, shown, device_keys
):
    """They must not use up the push budget iOS gives the urgent ones."""
    session = setup[3]
    courier.run(minutes=1)
    rename(session, "A better title")
    (renamed,) = pushes(courier.run())
    assert not renamed.urgent
    assert renamed.timestamp is not None
    assert phases(renamed, device_keys) == [("A better title", "running")]

    for status in ("completed", "in_progress", "pending", "cancelled"):
        Todo.objects.create(session=session, content="Step", status=status)
        courier.run(seconds=1)
        NotificationOutbox().record_activity(
            "harness.todo_updated", {"session_id": str(session.id)}
        )
    assert pushes(courier.run()) == []
    (stepped,) = pushes(courier.run(seconds=30))
    assert not stepped.urgent
    assert stepped.timestamp == renamed.timestamp + 10
    (row,) = device_keys.open(stepped.payload)["activities"]
    assert (row["stepsDone"], row["stepsTotal"]) == (1, 3)


def test_what_looks_the_same_is_not_sent_again(courier, setup, shown):
    session = setup[3]
    courier.run(minutes=1)
    NotificationOutbox().record_changed(session.id)
    NotificationOutbox().record_activity(
        "harness.session_status", {"session_id": str(session.id), "status": "busy"}
    )
    assert pushes(courier.run(minutes=1)) == []


def test_a_long_run_is_confirmed_now_and_then(courier, setup, shown):
    beats = pushes(courier.run(hours=2))
    assert len(beats) == 6
    assert not any(beat.urgent for beat in beats)
    for beat in beats:
        assert beat.ttl == policy.ACTIVITY_LIFETIME.total_seconds()


def test_a_missed_event_corrects_itself(courier, setup, shown, device_keys):
    """Nothing depends on an event: the next look reads what is true."""
    message = setup[4]
    message.finish, message.completed_at = "stop", timezone.now()
    message.save()
    HarnessSession.objects.filter(id=message.session_id).update(status="idle")
    (update,) = pushes(courier.run(minutes=20))
    assert phases(update, device_keys) == [("Build feature", "completed")]


def test_pushes_of_one_second_wait_for_the_next(courier, setup, shown, device_keys):
    """IOS ignores a push that is not newer than the last one."""
    message = setup[4]
    _, other_message = another_run(setup, "Fix tests")
    courier.run(minutes=1)
    end_run(message)
    (first,) = pushes(courier.run())
    end_run(other_message)
    assert pushes(courier.run()) == []
    (second,) = pushes(courier.run(seconds=1))
    assert first.timestamp is not None
    assert second.timestamp == first.timestamp + 1
    assert dict(phases(second, device_keys)) == {
        "Fix tests": "completed",
        "Build feature": "completed",
    }


def test_a_push_that_failed_is_repeated_with_the_newest_state(
    courier, setup, shown, device_keys
):
    """An outage of any length ends with the true state on the phone."""
    message = setup[4]
    _, other_message = another_run(setup, "Fix tests")
    courier.run(minutes=1)
    courier.proxy.send.return_value = RETRY
    end_run(message)
    attempts = pushes(courier.run(minutes=20))
    assert 10 <= len(attempts) <= 16
    end_run(other_message)
    courier.proxy.send.return_value = SENT
    (*_, update) = pushes(courier.run(minutes=2))
    assert dict(phases(update, device_keys)) == {
        "Fix tests": "completed",
        "Build feature": "completed",
    }
    shown.refresh_from_db()
    assert shown.activity_attempts == 0


def test_a_state_that_may_have_arrived_is_corrected_when_it_passes(
    courier, setup, shown, device_keys
):
    """The phone may show the question although the push counted as failed."""
    org, _, workspace, session, _ = setup
    courier.run(minutes=1)
    question = QuestionRequest.objects.create(
        organization_id=org.id, workspace_id=workspace.id, session_id=session.id
    )
    event = {"session_id": str(session.id), "request_id": str(question.id)}
    courier.proxy.send.return_value = IN_DOUBT
    NotificationOutbox().record_activity("harness.question_required", event)
    (asked,) = pushes(courier.run())
    assert phases(asked, device_keys) == [("Build feature", "waiting_for_input")]
    question.status = "answered"
    question.save()
    courier.proxy.send.return_value = SENT
    (corrected, *_) = pushes(courier.run(seconds=10))
    assert phases(corrected, device_keys) == [("Build feature", "running")]


def test_a_failed_confirmation_is_repeated(courier, setup, shown):
    """Else a run looks outdated until the next one is due."""
    courier.run(minutes=19)
    courier.proxy.send.return_value = RETRY
    assert len(pushes(courier.run(minutes=2))) > 1
    courier.proxy.send.return_value = SENT
    assert len(pushes(courier.run(minutes=2))) == 1


def test_a_retry_waits_as_long_as_the_proxy_asks(courier, setup, shown):
    courier.run(minutes=1)
    courier.proxy.send.return_value = DeliveryResult("retry", "proxy_429", 300)
    end_run(setup[4])
    assert len(pushes(courier.run())) == 1
    assert pushes(courier.run(seconds=299)) == []
    assert len(pushes(courier.run(seconds=1))) == 1


def test_an_activity_gone_from_the_phone_is_forgotten(courier, setup, shown):
    """Its token is dead; the app reports the next one."""
    courier.run(minutes=1)
    courier.proxy.send.return_value = DeliveryResult("invalid", "proxy_410")
    end_run(setup[4])
    assert len(pushes(courier.run())) == 1
    courier.proxy.send.return_value = SENT
    start_run(setup[3])
    assert pushes(courier.run(hours=1)) == []
    shown.refresh_from_db()
    assert shown.encrypted_activity_handle == ""


def test_deleted_chats_leave_the_activity(
    courier, setup, shown, device_keys, monkeypatch
):
    _, _, _, session, message = setup
    other, other_message = another_run(setup, "Fix tests")
    end_run(message)
    end_run(other_message)
    courier.run(minutes=1)
    monkeypatch.setattr(session_hosts, "close_sessions", AsyncMock())
    harness = HarnessService(emit=AsyncMock())

    asyncio.run(harness.delete_session(session.id))
    (update,) = pushes(courier.run())
    assert phases(update, device_keys) == [("Fix tests", "completed")]
    asyncio.run(harness.delete_session(other.id))
    (ended,) = pushes(courier.run(seconds=1))
    assert ended.type == "activity_end"


def test_ios_gets_a_new_activity_before_it_ends_the_old_one(courier, setup, device):
    """Eight hours after its start iOS freezes an activity on the Lock Screen."""
    show_activity(device)
    *_, ended = pushes(courier.run(hours=12))
    assert ended.type == "activity_end"
    assert ended.timestamp is not None
    shown_for = datetime.fromtimestamp(ended.timestamp, UTC) - (
        courier.clock.time - timedelta(hours=12)
    )
    assert abs(shown_for - policy.ACTIVITY_MAX_AGE) < timedelta(seconds=2)


def test_the_phone_shows_the_activity_of_its_last_registration(
    courier, setup, shown, device_keys
):
    """Switching organizations keeps the activity but changes whose runs it shows."""
    user = setup[1]
    other = Organization.objects.create(name="Other", slug=f"o-{uuid.uuid4().hex}")
    Membership.objects.create(user=user, organization=other, role="member")
    second = NotificationService().register(
        user, other.id, uuid.uuid4(), registration(device_keys)
    )
    show_activity(second)
    # The other organization has no runs to show.
    (ended,) = pushes(courier.run(minutes=1))
    assert ended.type == "activity_end"
    end_run(setup[4])
    assert pushes(courier.run(hours=1)) == []
    shown.refresh_from_db()
    second.refresh_from_db()
    assert shown.encrypted_activity_handle == ""
    assert second.encrypted_activity_handle == ""


@pytest.mark.parametrize("revocation", ["membership", "password"])
def test_a_revoked_registration_clears_the_lock_screen(
    courier, setup, shown, device_keys, revocation
):
    """The activity must not keep showing runs of an account that lost access."""
    user = setup[1]
    courier.run(minutes=1)
    if revocation == "password":
        user.set_password("changed after the phone was lost")
        user.save()
    else:
        Membership.objects.filter(user=user).delete()
    (ended,) = pushes(courier.run(minutes=20))
    assert ended.type == "activity_end"
    assert device_keys.open(ended.payload)["activities"] == []
    is_kept = MobileDevice.objects.filter(id=shown.id).exists()
    assert is_kept == (revocation == "membership")


def signed_in(user) -> uuid.UUID:
    """Another sign-in of *user*; return its login session."""
    DjangoJWTBackend().generate_tokens(user)
    return LoginSession.objects.filter(user=user).latest("created_at").id


@pytest.mark.parametrize("everywhere", [True, False])
def test_a_phone_signed_out_from_elsewhere_shows_and_hears_nothing_more(
    courier, setup, device_keys, everywhere
):
    """The remedy for a lost phone, which itself reports nothing any more."""
    org, user, *_ = setup
    phone_session = signed_in(user)
    phone = NotificationService().register(
        user,
        org.id,
        uuid.uuid4(),
        registration(device_keys),
        login_session_id=phone_session,
    )
    show_activity(phone)
    courier.run(minutes=1)
    if everywhere:
        LoginSessionService().end_all(user)
    else:
        LoginSessionService().end(user, phone_session)
    end_run(setup[4])
    (ended,) = courier.run(hours=1)
    assert ended.type == "activity_end"
    assert device_keys.open(ended.payload)["activities"] == []
    assert not MobileDevice.objects.filter(id=phone.id).exists()


def test_a_registration_of_an_earlier_release_ends_with_any_sign_out(
    courier, setup, shown
):
    """LEGACY(device-without-session): it may be the phone that was signed out."""
    user = setup[1]
    courier.run(minutes=1)
    LoginSessionService().end(user, signed_in(user))
    (ended,) = courier.run(minutes=1)
    assert ended.type == "activity_end"
    assert not MobileDevice.objects.filter(id=shown.id).exists()


def test_the_phone_a_password_is_changed_on_keeps_its_activity(
    courier, setup, device_keys
):
    """It registers again at once, with the session it gets in return."""
    org, user, *_ = setup
    phone_id = uuid.uuid4()

    def register() -> MobileDevice:
        return NotificationService().register(
            user,
            org.id,
            phone_id,
            registration(device_keys),
            login_session_id=signed_in(user),
        )

    show_activity(register())
    courier.run(minutes=1)
    end_run(setup[4])
    assert len(pushes(courier.run(seconds=7))) == 1
    AccountService().change_password(user, "another-correct-password")
    # Neither the alert due now nor another run ends anything meanwhile.
    another_run(setup, "Fix tests")
    assert courier.run(seconds=3) == []
    register()
    sent = [push.type for push in courier.run(minutes=1)]
    assert sorted(sent) == ["activity_update", "alert"]
    assert is_shown(MobileDevice.objects.get(id=phone_id))


def test_a_revocation_before_the_alert_is_due_clears_the_lock_screen_too(
    courier, setup, shown
):
    """The alert finds the registration revoked first."""
    user, message = setup[1], setup[4]
    courier.run(minutes=1)
    end_run(message)
    courier.run(seconds=3)
    user.set_password("changed after the phone was lost")
    user.save()
    (ended,) = courier.run(minutes=1)
    assert ended.type == "activity_end"
    assert not MobileDevice.objects.filter(id=shown.id).exists()


def test_turning_live_activities_off_stops_every_push(
    courier, setup, shown, device_keys
):
    org, user, *_ = setup
    NotificationService().register(
        user,
        org.id,
        shown.id,
        registration(device_keys, live_activities_enabled=False),
    )
    end_run(setup[4])
    assert pushes(courier.run(hours=1)) == []


@pytest.mark.parametrize(
    ("field", "value", "code"),
    [
        ("encryption_key", "BAAA", "invalid_destination"),
        ("encrypted_auth_secret", "not-a-fernet-token", "invalid_destination"),
        ("encryption_key", "", "encryption_key_missing"),
        ("activity_encryption_key", "BAAA", "invalid_destination"),
    ],
)
def test_unusable_keys_send_nothing_and_are_not_retried(
    courier, setup, shown, field, value, code
):
    MobileDevice.objects.filter(id=shown.id).update(**{field: value})
    end_run(setup[4])
    with rendered_logs() as logs:
        assert pushes(courier.run(hours=1)) == []
    assert logs.event("live_activity_push_not_sent")["code"] == code


def test_the_activity_is_sealed_with_keys_of_its_own(
    courier, setup, device_keys, activity_keys
):
    """IOS keeps the keychain, and so the alerts' key, from a Live Activity."""
    org, user, *_ = setup
    fields = {
        "remote_start_handle": "start-handle",
        **activity_encryption(activity_keys),
    }
    device = NotificationService().register(
        user, org.id, uuid.uuid4(), registration(device_keys, **fields)
    )
    started = pushes(courier.run(minutes=1))
    show_activity(device)
    end_run(setup[4])
    sent = courier.run(minutes=1)
    mark_read(setup[3])
    ended = pushes(courier.run(minutes=5))

    activity = [*started, *pushes(sent), *ended]
    assert [push.type for push in activity] == [
        "activity_start",
        "activity_update",
        "activity_end",
    ]
    for push in activity:
        assert activity_keys.open(push.payload)["deviceId"] == str(device.id)
        with pytest.raises(InvalidTag):
            device_keys.open(push.payload)
    (alert,) = [message for message in sent if message.type == "alert"]
    assert device_keys.open(alert.payload)["title"] == "Agent finished"


def test_unexpected_failures_retry_and_log_no_content(courier, setup, shown):
    courier.proxy.send.side_effect = RuntimeError(f"Build feature · {SECRET}")
    courier.run(seconds=1)
    end_run(setup[4])
    with rendered_logs() as logs:
        courier.run()
    logs.assert_secret_safe("live_activity_refresh_failed")
    assert logs.event("live_activity_refresh_failed")["device_id"] == str(shown.id)
    assert "Build feature" not in logs.text
    courier.proxy.send.side_effect = None
    assert len(pushes(courier.run(minutes=1))) == 1


def test_the_app_reads_the_same_state_from_the_api(
    client, courier, setup, headers, device, monkeypatch
):
    _, _, _, session, message = setup
    other, _ = another_run(setup, "Fix tests")
    end_run(message)
    path = f"/api/v1/notifications/devices/{device.id}/activity/"
    response = client.get(path, **headers)
    assert response.status_code == 200
    snapshot = response.json()
    assert (snapshot["activeCount"], snapshot["finishedCount"]) == (1, 1)
    assert [
        (row["sessionId"], row["phase"], row["finishedAt"] is None)
        for row in snapshot["activities"]
    ] == [(str(other.id), "running", True), (str(session.id), "completed", False)]
    assert snapshot["staleAt"] is None

    # Reading it anywhere takes it off.
    monkeypatch.setattr(realtime, "emit_to_frontend", AsyncMock())
    read = client.post(f"/api/v1/harness/sessions/{session.id}/read", **headers)
    assert read.status_code == 204
    assert client.get(path, **headers).json()["finishedCount"] == 0
    device.refresh_from_db()
    assert device.activity_due_at == timezone.now()


def test_a_new_token_of_the_shown_activity_replaces_the_old_one(courier, setup, shown):
    """IOS rotates tokens; the activity is as old as it was."""
    shown.refresh_from_db()
    began = shown.activity_started_at
    courier.run(minutes=5)
    show_activity(shown, "rotated", started_at=began)
    (update,) = pushes(courier.run())
    assert update.handle == "rotated"
    shown.refresh_from_db()
    assert shown.activity_started_at == began
    assert decrypt_value(shown.encrypted_activity_handle) == "rotated"
