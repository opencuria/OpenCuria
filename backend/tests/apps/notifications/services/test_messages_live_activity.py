"""Live Activity: running and waiting runs, then checked-off runs until read or due."""

import asyncio
import uuid
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from typing import Any
from unittest.mock import AsyncMock

import pytest
from django.utils import timezone

from apps.harness.mcp_client.session_host import session_hosts
from apps.harness.models.sessions import HarnessMessage, HarnessSession
from apps.harness.services import HarnessService
from apps.harness.sessions.activity import ActivityRow, ConversationActivity
from apps.harness.sessions.conversations import ConversationService
from apps.harness.sessions.events import ConversationEvents
from apps.notifications import policy
from apps.notifications.encryption import ACTIVITY_PADDED_SIZE
from apps.notifications.models import MobileDevice, PushDelivery
from apps.notifications.policy import CLAIM_LEASE
from apps.notifications.proxy import DeliveryResult
from apps.notifications.repositories import NotificationRepository
from apps.notifications.schemas import ActivityRegistrationIn
from apps.notifications.services.delivery import NotificationDelivery
from apps.notifications.services.devices import NotificationService
from apps.notifications.services.messages import (
    MAX_ACTIVITY_ROWS,
    activity_snapshot,
    encode,
)
from apps.notifications.services.outbox import NotificationOutbox
from common import realtime
from common.utils import encrypt_value
from tests.apps.notifications.conftest import drain, fake_proxy, finish, sent

pytestmark = pytest.mark.django_db(transaction=True)


def conversation(title: str = "Build feature") -> ConversationActivity:
    return ConversationActivity(
        id=uuid.uuid4(),
        organization_id=uuid.uuid4(),
        workspace_id=uuid.uuid4(),
        workspace_owner_id=1,
        workspace_name="Workspace",
        title=title,
        status="busy",
    )


def with_activity(device: MobileDevice) -> MobileDevice:
    """The app started a Live Activity and registered its token's handle."""
    MobileDevice.objects.filter(id=device.id).update(
        encrypted_activity_handle=encrypt_value("activity-handle")
    )
    device.refresh_from_db()
    return device


def another_run(setup, title: str) -> tuple[HarnessSession, HarnessMessage]:
    """A second conversation of the same owner, running now."""
    org, user, workspace, *_ = setup
    session = HarnessSession.objects.create(
        workspace=workspace,
        organization_id=org.id,
        created_by=user,
        title=title,
        status="busy",
    )
    return session, HarnessMessage.objects.create(session=session, role="assistant")


def complete(session: HarnessSession, message: HarnessMessage, **outcome) -> None:
    """End a run like the harness and record its completion."""
    finish(message, **outcome)
    session.status = "idle"
    session.save()
    NotificationOutbox().record_finished(message.id)


def mark_read(session: HarnessSession) -> None:
    """Read the chat like any client does (the feed fan-out is stubbed)."""
    events = ConversationEvents(emit=AsyncMock())
    ConversationService(events=events).mark_session_read(session.id)


def shown(transport, keys) -> list[tuple[str, dict[str, Any]]]:
    """Every Live Activity message handed to the proxy, decrypted."""
    return [
        (message.type, keys.open(message.payload))
        for message in sent(transport, "activity")
    ]


def activity_rows(snapshot: Mapping[str, object]) -> list[dict[str, Any]]:
    """Return the snapshot's activity rows."""
    activities = snapshot["activities"]
    assert isinstance(activities, list)
    assert all(isinstance(row, dict) for row in activities)
    return activities


def phases(snapshot: Mapping[str, object]) -> list[tuple[str, str]]:
    return [(row["title"], row["phase"]) for row in activity_rows(snapshot)]


def test_rows_show_attention_then_running_then_most_recently_finished():
    device = MobileDevice(id=uuid.uuid4(), organization_id=uuid.uuid4())
    now = datetime(2026, 12, 1, 12, 0, 30, 123456, tzinfo=UTC)
    snapshot = activity_snapshot(
        device,
        [
            ActivityRow(conversation("Running"), "running"),
            ActivityRow(conversation("Question"), "waiting_for_input"),
        ],
        [
            ActivityRow(conversation("Earlier"), "error", now - timedelta(minutes=9)),
            ActivityRow(conversation("Latest"), "completed", now),
        ],
    )
    assert (snapshot["activeCount"], snapshot["finishedCount"]) == (2, 2)
    assert len(activity_rows(snapshot)) == MAX_ACTIVITY_ROWS
    assert phases(snapshot) == [
        ("Question", "waiting_for_input"),
        ("Running", "running"),
        ("Latest", "completed"),
    ]
    assert [row["finishedAt"] for row in activity_rows(snapshot)] == [
        None,
        None,
        "2026-12-01T12:00:30Z",
    ]
    only_finished = activity_snapshot(
        device,
        [],
        [
            ActivityRow(conversation("Earlier"), "interrupted", now),
            ActivityRow(conversation("Latest"), "completed", now + timedelta(1)),
        ],
    )
    assert only_finished["activeCount"] == 0
    assert phases(only_finished) == [
        ("Latest", "completed"),
        ("Earlier", "interrupted"),
    ]
    assert activity_snapshot(device, [], [])["activities"] == []


def test_the_largest_snapshot_fits_the_padded_activity_ciphertext():
    device = MobileDevice(id=uuid.uuid4(), organization_id=uuid.uuid4())
    widest = ConversationActivity(
        id=uuid.uuid4(),
        organization_id=uuid.uuid4(),
        workspace_id=uuid.uuid4(),
        workspace_owner_id=1,
        workspace_name="😀" * 255,
        title="😀" * 255,
        status="busy",
    )
    rows = [
        ActivityRow(widest, "waiting_for_approval", timezone.now())
        for _ in range(99999)
    ]
    snapshot = activity_snapshot(device, rows, rows)
    assert len(activity_rows(snapshot)) == MAX_ACTIVITY_ROWS
    # Every shown row as long as any row can get, even in impossible combinations.
    for row in activity_rows(snapshot):
        row["finishedAt"] = "2026-12-01T12:00:00Z"
    assert len(encode(snapshot)) <= ACTIVITY_PADDED_SIZE


def test_a_finished_run_is_checked_off_while_the_other_keeps_running(
    setup, device, device_keys
):
    _, _, _, session, message = setup
    with_activity(device)
    other, _ = another_run(setup, "Fix tests")
    complete(session, message)
    transport = fake_proxy()
    drain(NotificationDelivery(transport))
    (kind, snapshot), *_ = reversed(shown(transport, device_keys))
    assert kind == "activity_update"
    assert (snapshot["activeCount"], snapshot["finishedCount"]) == (1, 1)
    assert phases(snapshot) == [
        ("Fix tests", "running"),
        ("Build feature", "completed"),
    ]
    assert snapshot["activities"][0]["sessionId"] == str(other.id)
    assert snapshot["activities"][1]["finishedAt"].endswith("Z")
    (alert,) = sent(transport)
    assert device_keys.open(alert.payload)["title"] == "Agent finished"
    device.refresh_from_db()
    assert device.encrypted_activity_handle


def test_checked_off_runs_keep_the_activity_up_until_their_chat_is_read(
    setup, device, device_keys
):
    org, user, _, session, message = setup
    transport = fake_proxy()
    delivery = NotificationDelivery(transport)
    NotificationService().register_activity(
        user, org.id, device.id, ActivityRegistrationIn(push_handle="activity-handle")
    )
    drain(delivery)
    complete(session, message, reason="error", error="Invalid API key")
    drain(delivery)
    running, failed = sent(transport, "activity")
    assert running.type == failed.type == "activity_update"
    assert running.handle == failed.handle == "activity-handle"
    assert failed.stale_date == failed.timestamp + policy.ACTIVITY_STALE_SECONDS
    assert failed.dismissal_date is None
    assert phases(device_keys.open(running.payload)) == [("Build feature", "running")]
    snapshot = device_keys.open(failed.payload)
    assert (snapshot["activeCount"], snapshot["finishedCount"]) == (0, 1)
    assert phases(snapshot) == [("Build feature", "error")]
    device.refresh_from_db()
    assert device.encrypted_activity_handle

    # Read in any client: the web app and the app share this read marker.
    mark_read(session)
    drain(delivery)
    ended = sent(transport, "activity")[-1]
    assert ended.type == "activity_end"
    assert ended.dismissal_date == ended.timestamp
    assert device_keys.open(ended.payload)["activities"] == []
    assert len(ended.payload) == len(failed.payload)
    assert running.timestamp < failed.timestamp < ended.timestamp
    device.refresh_from_db()
    assert device.encrypted_activity_handle == ""


def test_reading_one_chat_leaves_the_other_checked_off_run(setup, device, device_keys):
    _, _, _, session, message = setup
    with_activity(device)
    other, other_message = another_run(setup, "Fix tests")
    complete(session, message)
    complete(other, other_message, reason="aborted", error="aborted by user")
    transport = fake_proxy()
    delivery = NotificationDelivery(transport)
    drain(delivery)
    mark_read(session)
    drain(delivery)
    kind, snapshot = shown(transport, device_keys)[-1]
    assert kind == "activity_update"
    assert (snapshot["activeCount"], snapshot["finishedCount"]) == (0, 1)
    assert phases(snapshot) == [("Fix tests", "interrupted")]


def expiries(device: MobileDevice) -> list[PushDelivery]:
    """The device's pending refreshes that take a checked-off run off."""
    return list(
        PushDelivery.objects.filter(
            device=device, event_key__startswith="expire:", status="pending"
        )
    )


def finished_ago(message: HarnessMessage, age: timedelta) -> None:
    HarnessMessage.objects.filter(id=message.id).update(
        completed_at=timezone.now() - age
    )
    message.refresh_from_db()


def test_a_checked_off_run_leaves_when_its_time_is_up(setup, device, device_keys):
    _, _, _, session, message = setup
    with_activity(device)
    complete(session, message)
    transport = fake_proxy()
    delivery = NotificationDelivery(transport)
    drain(delivery)
    assert sent(transport, "activity")[-1].type == "activity_update"
    # Showing the checked-off run scheduled the refresh that takes it off.
    message.refresh_from_db()
    (expiry,) = expiries(device)
    due = policy.activity_expiry(message.completed_at)
    assert expiry.event_key == f"expire:{int(due.timestamp())}"
    assert expiry.kind == "activity"
    assert expiry.attempts == 0
    assert expiry.payload == {"organization_id": str(device.organization_id)}
    assert expiry.available_at == expiry.due_at == due
    drain(delivery)
    assert len(sent(transport, "activity")) == 1  # Not due yet.

    # The retention period passes: the scheduled refresh ends the activity.
    finished_ago(message, policy.ACTIVITY_RETENTION + timedelta(seconds=5))
    PushDelivery.objects.filter(id=expiry.id).update(
        available_at=policy.activity_expiry(message.completed_at),
        due_at=policy.activity_expiry(message.completed_at),
    )
    drain(delivery)
    expiry.refresh_from_db()
    assert expiry.status == "sent"
    ended = sent(transport, "activity")[-1]
    assert ended.type == "activity_end"
    assert ended.dismissal_date == ended.timestamp
    assert device_keys.open(ended.payload)["activities"] == []
    assert expiries(device) == []


def test_runs_finishing_in_one_second_leave_with_one_refresh():
    first = datetime(2026, 12, 1, 12, 0, 0, 1000, tzinfo=UTC)
    last = first.replace(microsecond=999999)
    assert policy.activity_expiry(first) == policy.activity_expiry(last)
    assert policy.activity_expiry(last) >= last + policy.ACTIVITY_RETENTION
    exact = first.replace(microsecond=0)
    assert policy.activity_expiry(exact) == exact + policy.ACTIVITY_RETENTION


def test_the_retention_period_is_one_setting(setup, device, device_keys, monkeypatch):
    """Without retention a finished run ends the activity at once."""
    _, _, _, session, message = setup
    with_activity(device)
    monkeypatch.setattr(policy, "ACTIVITY_RETENTION", timedelta(0))
    complete(session, message)
    transport = fake_proxy()
    drain(NotificationDelivery(transport))
    (ended,) = sent(transport, "activity")
    assert ended.type == "activity_end"
    assert expiries(device) == []


def test_an_activity_started_later_still_drops_an_earlier_run_in_time(
    setup, device, device_keys
):
    """Expiry follows what a push shows, even for runs older than repair's window."""
    org, user, _, session, message = setup
    complete(session, message)
    assert not PushDelivery.objects.filter(device=device, kind="activity").exists()
    finished_ago(message, timedelta(minutes=20))
    another_run(setup, "Fix tests")
    # The app starts an activity for the new run and registers its token.
    NotificationService().register_activity(
        user, org.id, device.id, ActivityRegistrationIn(push_handle="activity-handle")
    )
    transport = fake_proxy()
    drain(NotificationDelivery(transport))
    (update,) = sent(transport, "activity")
    assert phases(device_keys.open(update.payload)) == [
        ("Fix tests", "running"),
        ("Build feature", "completed"),
    ]
    (expiry,) = expiries(device)
    assert expiry.due_at == policy.activity_expiry(message.completed_at)


def test_the_next_expiry_follows_the_rows_including_hidden_ones(
    setup, device, device_keys
):
    _, _, _, session, message = setup
    with_activity(device)
    complete(session, message)
    finished_ago(message, timedelta(minutes=25))
    for index in range(MAX_ACTIVITY_ROWS):
        complete(*another_run(setup, f"Run {index}"))
    transport = fake_proxy()
    delivery = NotificationDelivery(transport)
    drain(delivery)
    snapshot = device_keys.open(sent(transport, "activity")[-1].payload)
    assert snapshot["finishedCount"] == MAX_ACTIVITY_ROWS + 1
    assert "Build feature" not in {title for title, _ in phases(snapshot)}
    (expiry,) = expiries(device)
    assert expiry.due_at == policy.activity_expiry(message.completed_at)

    # Reading the oldest run moves the refresh to the next run that leaves.
    mark_read(session)
    drain(delivery)
    (expiry,) = expiries(device)
    oldest = HarnessMessage.objects.filter(
        session__title="Run 0", role="assistant"
    ).get()
    assert oldest.completed_at is not None
    assert expiry.due_at == policy.activity_expiry(oldest.completed_at)


def test_pushes_to_one_activity_never_share_a_timestamp(setup, device, device_keys):
    """iOS ignores a push that is not newer than the last; wait for the next second."""
    _, _, _, session, message = setup
    with_activity(device)
    other, other_message = another_run(setup, "Fix tests")
    transport = fake_proxy()
    delivery = NotificationDelivery(transport)
    complete(session, message)
    drain(delivery)
    (first,) = sent(transport, "activity")
    device.refresh_from_db()
    assert device.activity_timestamp == first.timestamp
    complete(other, other_message)
    # Still the second of the last push: put back without counting an attempt.
    last = int(timezone.now().timestamp()) + 1
    MobileDevice.objects.filter(id=device.id).update(activity_timestamp=last)
    while asyncio.run(delivery.process_one()):
        pass
    job = PushDelivery.objects.get(
        device=device, kind="activity", event_key=f"finished:{other_message.id}"
    )
    assert (job.status, job.attempts, job.error_code) == (
        "pending",
        0,
        "activity_ordering",
    )
    assert job.available_at > timezone.now()
    assert len(sent(transport, "activity")) == 1
    drain(delivery)
    first, second = sent(transport, "activity")
    assert second.timestamp > last
    assert phases(device_keys.open(second.payload)) == [
        ("Fix tests", "completed"),
        ("Build feature", "completed"),
    ]
    job.refresh_from_db()
    assert (job.status, job.attempts, job.error_code) == ("sent", 1, "")
    device.refresh_from_db()
    assert device.activity_timestamp == second.timestamp


def test_one_push_covers_every_due_refresh_of_the_device(setup, device, device_keys):
    _, _, _, session, message = setup
    with_activity(device)
    other, other_message = another_run(setup, "Fix tests")
    complete(session, message)
    complete(other, other_message)
    mark_read(session)
    transport = fake_proxy()
    drain(NotificationDelivery(transport))
    (update,) = sent(transport, "activity")
    assert phases(device_keys.open(update.payload)) == [("Fix tests", "completed")]
    jobs = PushDelivery.objects.filter(device=device, kind="activity").exclude(
        event_key__startswith="expire:"
    )
    assert sorted(jobs.values_list("status", flat=True)) == [
        "sent",
        "superseded",
        "superseded",
    ]


def test_finished_runs_and_gates_reach_the_activity_at_once(setup, device, device_keys):
    """They come with an alert; a routine refresh may wait for the device."""
    org, user, _, session, message = setup
    transport = fake_proxy()
    delivery = NotificationDelivery(transport)
    NotificationService().register_activity(
        user, org.id, device.id, ActivityRegistrationIn(push_handle="activity-handle")
    )
    drain(delivery)
    request = uuid.uuid4()
    NotificationOutbox().record_activity(
        "harness.question_required",
        {"session_id": str(session.id), "request_id": str(request)},
    )
    drain(delivery)
    complete(session, message)
    drain(delivery)
    mark_read(session)
    drain(delivery)
    reconcile, gate, finished, read = sent(transport, "activity")
    assert [message.urgent for message in (reconcile, gate, finished, read)] == [
        False,
        True,
        True,
        False,  # An end is always delivered at once.
    ]
    assert read.type == "activity_end"
    assert PushDelivery.objects.get(
        device=device, kind="activity", event_key=f"finished:{message.id}"
    ).payload == {"organization_id": str(org.id), "urgent": True}


def test_a_routine_refresh_keeps_the_urgency_of_what_it_covers(setup, device):
    _, _, _, session, message = setup
    with_activity(device)
    NotificationRepository.enqueue(
        device,
        "heartbeat:1",
        "activity",
        {"organization_id": str(device.organization_id)},
        due_at=timezone.now() - timedelta(seconds=1),
    )
    complete(session, message)
    transport = fake_proxy()
    drain(NotificationDelivery(transport))
    (update,) = sent(transport, "activity")
    assert update.urgent
    statuses = dict(
        PushDelivery.objects.filter(device=device, kind="activity")
        .exclude(event_key__startswith="expire:")
        .values_list("event_key", "status")
    )
    assert statuses == {"heartbeat:1": "sent", f"finished:{message.id}": "superseded"}


def test_a_failed_push_leaves_the_other_refreshes_due(setup, device):
    _, _, _, session, message = setup
    with_activity(device)
    other, other_message = another_run(setup, "Fix tests")
    complete(session, message)
    complete(other, other_message)
    transport = fake_proxy(DeliveryResult("retry", "proxy_unreachable"))
    delivery = NotificationDelivery(transport)
    while asyncio.run(delivery.process_one()):
        pass
    jobs = PushDelivery.objects.filter(device=device, kind="activity")
    assert set(jobs.values_list("status", flat=True)) == {"pending"}
    assert expiries(device) == []


def test_deleting_a_checked_off_chat_takes_it_off(
    setup, device, device_keys, monkeypatch
):
    _, _, _, session, message = setup
    with_activity(device)
    other, other_message = another_run(setup, "Fix tests")
    complete(session, message)
    complete(other, other_message)
    transport = fake_proxy()
    delivery = NotificationDelivery(transport)
    drain(delivery)
    monkeypatch.setattr(session_hosts, "close_sessions", AsyncMock())
    harness = HarnessService(emit=AsyncMock())

    asyncio.run(harness.delete_session(session.id))
    drain(delivery)
    kind, snapshot = shown(transport, device_keys)[-1]
    assert kind == "activity_update"
    assert phases(snapshot) == [("Fix tests", "completed")]
    asyncio.run(harness.delete_session(other.id))
    drain(delivery)
    kind, snapshot = shown(transport, device_keys)[-1]
    assert kind == "activity_end"
    assert snapshot["activities"] == []


def test_reads_refresh_only_activities_showing_that_finished_run(setup, device):
    _, _, _, session, message = setup
    outbox = NotificationOutbox()

    def reads() -> list[str]:
        return list(
            PushDelivery.objects.filter(event_key__startswith="read:").values_list(
                "event_key", flat=True
            )
        )

    with_activity(device)
    outbox.record_read(session.id)
    assert reads() == []  # Still running.
    finish(message)
    MobileDevice.objects.filter(id=device.id).update(encrypted_activity_handle="")
    outbox.record_read(session.id)
    assert reads() == []  # No Live Activity on the device.
    with_activity(device)
    HarnessMessage.objects.filter(id=message.id).update(
        completed_at=timezone.now() - policy.ACTIVITY_RETENTION
    )
    outbox.record_read(session.id)
    assert reads() == []  # Already off the activity.
    HarnessMessage.objects.filter(id=message.id).update(completed_at=timezone.now())
    outbox.record_read(session.id)
    outbox.record_read(session.id)
    assert reads() == [f"read:{message.id}"]
    job = PushDelivery.objects.get(event_key=f"read:{message.id}")
    assert job.payload == {"organization_id": str(device.organization_id)}


def test_marking_a_chat_read_over_rest_refreshes_the_activity(
    client, setup, headers, device, monkeypatch
):
    _, _, _, session, message = setup
    monkeypatch.setattr(realtime, "emit_to_frontend", AsyncMock())
    with_activity(device)
    finish(message)
    response = client.post(f"/api/v1/harness/sessions/{session.id}/read", **headers)
    assert response.status_code == 204
    assert PushDelivery.objects.filter(
        device=device, event_key=f"read:{message.id}", kind="activity"
    ).exists()


def test_the_app_hydrates_checked_off_runs_from_the_snapshot_api(
    client, setup, headers, device
):
    _, _, _, session, message = setup
    other, _ = another_run(setup, "Fix tests")
    finish(message)
    response = client.get(
        f"/api/v1/notifications/devices/{device.id}/activity/", **headers
    )
    assert response.status_code == 200
    snapshot = response.json()
    assert (snapshot["activeCount"], snapshot["finishedCount"]) == (1, 1)
    assert [
        (row["sessionId"], row["phase"], row["finishedAt"] is None)
        for row in snapshot["activities"]
    ] == [(str(other.id), "running", True), (str(session.id), "completed", False)]


def test_scheduled_deliveries_wait_and_live_from_their_due_time(setup, device):
    due = timezone.now() + timedelta(minutes=30)
    NotificationRepository.enqueue(device, "scheduled", "activity", {}, due_at=due)
    assert NotificationRepository.claim(CLAIM_LEASE) is None
    # Due long ago: past its lifetime, it is dropped instead of arriving late.
    PushDelivery.objects.filter(event_key="scheduled").update(
        available_at=timezone.now(), due_at=timezone.now() - timedelta(minutes=16)
    )
    transport = fake_proxy()
    assert asyncio.run(NotificationDelivery(transport).process_one())
    assert PushDelivery.objects.get(event_key="scheduled").status == "expired"
    assert not transport.send.called
