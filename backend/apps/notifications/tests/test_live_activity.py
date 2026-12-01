"""Live Activity: running and waiting runs, then checked-off runs until read or due."""

import asyncio
import uuid
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from django.utils import timezone

from apps.harness.models import HarnessMessage, HarnessSession
from apps.harness.sessions.activity import ActivityRow, ConversationActivity
from apps.harness.sessions.conversations import ConversationService
from apps.harness.sessions.events import ConversationEvents
from common import realtime
from common.utils import encrypt_value

from .. import policy
from ..delivery import NotificationDelivery
from ..encryption import ACTIVITY_PADDED_SIZE
from ..messages import MAX_ACTIVITY_ROWS, activity_snapshot, encode
from ..models import MobileDevice, PushDelivery
from ..outbox import NotificationOutbox
from ..policy import CLAIM_LEASE
from ..repositories import NotificationRepository
from ..schemas import ActivityRegistrationIn
from ..services import NotificationService
from .conftest import fake_proxy, finish, sent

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


def drain(delivery: NotificationDelivery) -> None:
    while asyncio.run(delivery.process_one()):
        pass


def shown(transport, keys) -> list[tuple[str, dict]]:
    """Every Live Activity message handed to the proxy, decrypted."""
    return [
        (message.type, keys.open(message.payload))
        for message in sent(transport, "activity")
    ]


def phases(snapshot: dict) -> list[tuple[str, str]]:
    return [(row["title"], row["phase"]) for row in snapshot["activities"]]


def test_rows_show_attention_then_running_then_most_recently_finished():
    device = SimpleNamespace(id=uuid.uuid4(), organization_id=uuid.uuid4())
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
    assert len(snapshot["activities"]) == MAX_ACTIVITY_ROWS
    assert phases(snapshot) == [
        ("Question", "waiting_for_input"),
        ("Running", "running"),
        ("Latest", "completed"),
    ]
    assert [row["finishedAt"] for row in snapshot["activities"]] == [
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
    device = SimpleNamespace(id=uuid.uuid4(), organization_id=uuid.uuid4())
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
    assert len(snapshot["activities"]) == MAX_ACTIVITY_ROWS
    # Every shown row as long as any row can get, even in impossible combinations.
    for row in snapshot["activities"]:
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


def test_a_checked_off_run_leaves_when_its_time_is_up(setup, device, device_keys):
    _, _, _, session, message = setup
    with_activity(device)
    complete(session, message)
    message.refresh_from_db()
    expiry = PushDelivery.objects.get(event_key=f"expire:{message.id}")
    assert expiry.kind == "activity"
    assert expiry.payload == {"organization_id": str(device.organization_id)}
    due = message.completed_at + policy.ACTIVITY_RETENTION
    assert expiry.available_at == expiry.due_at == due
    transport = fake_proxy()
    delivery = NotificationDelivery(transport)
    drain(delivery)
    expiry.refresh_from_db()
    assert expiry.status == "pending" and expiry.attempts == 0
    assert sent(transport, "activity")[-1].type == "activity_update"

    # The retention period passes: the scheduled refresh ends the activity.
    finished_at = timezone.now() - policy.ACTIVITY_RETENTION - timedelta(seconds=5)
    HarnessMessage.objects.filter(id=message.id).update(completed_at=finished_at)
    PushDelivery.objects.filter(id=expiry.id).update(
        available_at=finished_at + policy.ACTIVITY_RETENTION,
        due_at=finished_at + policy.ACTIVITY_RETENTION,
    )
    drain(delivery)
    expiry.refresh_from_db()
    assert expiry.status == "sent"
    ended = sent(transport, "activity")[-1]
    assert ended.type == "activity_end"
    assert ended.dismissal_date == ended.timestamp
    assert device_keys.open(ended.payload)["activities"] == []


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


def test_expiry_is_scheduled_for_activities_started_later(setup, device):
    """A Live Activity started after the run finished still drops it in time."""
    _, _, _, session, message = setup
    assert not device.encrypted_activity_handle
    complete(session, message)
    assert PushDelivery.objects.filter(
        device=device, event_key=f"expire:{message.id}", kind="activity"
    ).exists()
    assert not PushDelivery.objects.filter(
        device=device, event_key=f"finished:{message.id}", kind="activity"
    ).exists()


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
