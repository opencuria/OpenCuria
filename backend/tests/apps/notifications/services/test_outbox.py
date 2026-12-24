"""Harness events become idempotent outbox rows for the right devices only."""

import asyncio
import json
import uuid
from unittest.mock import AsyncMock

import pytest

from apps.harness.models.interactions import QuestionRequest
from apps.harness.models.sessions import HarnessMessage, HarnessSession
from apps.harness.permissions.models import PermissionRequest
from apps.harness.runs.events import publish_assistant_run_finished
from apps.harness.services import HarnessService
from apps.harness.sessions.activity import ConversationActivityService
from apps.notifications.encryption import ACTIVITY_PADDED_SIZE
from apps.notifications.models import MobileDevice, PushDelivery
from apps.notifications.policy import ALERT_GRACE
from apps.notifications.schemas import DeviceRegistrationIn
from apps.notifications.services.delivery import NotificationDelivery
from apps.notifications.services.devices import NotificationService
from apps.notifications.services.messages import encode
from apps.notifications.services.outbox import NotificationOutbox
from apps.organizations.models import Membership, Organization
from apps.runners.models.workspaces import Workspace
from common.generated import realtime_frontend as frontend_events
from common.workspace_sharing import WorkspaceSharing
from tests.apps.accounts.factories import create_user
from tests.apps.notifications.conftest import fake_proxy, finish, registration

pytestmark = pytest.mark.django_db


@pytest.mark.parametrize("engine", ["native", "claude", "codex"])
@pytest.mark.django_db(transaction=True)
def test_finished_signal_is_idempotent_and_no_transcript_leaks(setup, device, engine):
    _, _, _, session, message = setup
    message.harness_id = engine
    message.content = "This private response must not appear on a lock screen"
    message.save()
    finish(message)
    asyncio.run(publish_assistant_run_finished(message.id, session_id=str(session.id)))
    assert PushDelivery.objects.count() == 1
    NotificationOutbox().record_finished(message.id)
    jobs = list(PushDelivery.objects.all())
    assert len(jobs) == 1
    assert jobs[0].payload["phase"] == "completed"
    assert message.content not in json.dumps(jobs[0].payload)


@pytest.mark.parametrize(
    ("reason", "error", "phase", "count"),
    [
        ("error", "provider failed", "error", 1),
        ("aborted", "aborted by user", "interrupted", 0),
    ],
)
def test_outcomes_distinguish_failure_and_user_stop(
    setup, device, reason, error, phase, count
):
    message = setup[4]
    finish(message, reason, error)
    NotificationOutbox().record_finished(message.id)
    assert PushDelivery.objects.count() == count
    if count:
        assert PushDelivery.objects.get().payload["phase"] == phase


def test_child_completion_and_foreign_workspace_do_not_notify(setup, device):
    org, _, workspace, session, _ = setup
    child = HarnessSession.objects.create(
        workspace=workspace, organization_id=org.id, parent=session
    )
    child_message = HarnessMessage.objects.create(session=child, role="assistant")
    finish(child_message)
    NotificationOutbox().record_finished(child_message.id)
    assert not PushDelivery.objects.exists()
    owner = create_user("other-owner@example.com")
    workspace.created_by = owner
    workspace.save()
    finish(setup[4])
    NotificationOutbox().record_finished(setup[4].id)
    assert not PushDelivery.objects.exists()


@pytest.mark.django_db(transaction=True)
def test_gate_events_include_child_attention_and_resolutions(setup, device):
    org, _, workspace, session, _ = setup
    child = HarnessSession.objects.create(
        workspace=workspace, organization_id=org.id, parent=session, status="busy"
    )
    question = QuestionRequest.objects.create(
        organization_id=org.id, workspace_id=workspace.id, session_id=child.id
    )
    harness = HarnessService(emit=AsyncMock())
    data = {
        "session_id": str(child.id),
        "root_session_id": str(session.id),
        "request_id": str(question.id),
    }
    asyncio.run(
        harness.emit_frontend(
            frontend_events.HARNESS_QUESTION_REQUIRED, data, str(workspace.id)
        )
    )
    alert = PushDelivery.objects.select_related("device__user").get()
    assert alert.payload["session_id"] == str(session.id)
    rows = ConversationActivityService().active_rows(
        device.organization_id, device.user_id
    )
    assert rows[0].phase == "waiting_for_input"
    question.status = "answered"
    question.save()
    proxy = fake_proxy()
    delivery = NotificationDelivery(proxy)
    result = asyncio.run(delivery.deliver(alert))
    assert result.code == "attention_resolved"
    assert not proxy.send.called


def test_permission_phase_is_current_and_payload_fits_its_padding(setup, device):
    org, user, workspace, session, _ = setup
    session.title = "😀" * 255
    session.save()
    workspace.name = "😀" * 255
    workspace.save()
    for _ in range(3):
        HarnessSession.objects.create(
            workspace=workspace,
            organization_id=org.id,
            created_by=user,
            title="😀" * 255,
            status="busy",
        )
    PermissionRequest.objects.create(
        organization_id=org.id,
        workspace_id=workspace.id,
        session_id=session.id,
        tool="exec",
    )
    snapshot = NotificationService().snapshot(user, org.id, device.id)
    assert snapshot["activeCount"] == 4
    assert snapshot["activities"][0]["phase"] == "waiting_for_approval"
    snapshot["activeCount"] = 99999
    for row in snapshot["activities"]:
        row["phase"] = "waiting_for_approval"
    assert len(encode(snapshot)) <= ACTIVITY_PADDED_SIZE


@pytest.mark.parametrize(
    ("model", "phase"),
    [
        (PermissionRequest, "waiting_for_approval"),
        (QuestionRequest, "waiting_for_input"),
    ],
)
def test_attention_targets_its_own_root_among_runs_in_one_workspace(
    setup, device, model, phase
):
    org, user, workspace, session, _ = setup
    other = HarnessSession.objects.create(
        workspace=workspace, organization_id=org.id, status="busy", title="Other run"
    )
    HarnessMessage.objects.create(session=other, role="assistant")
    child = session
    for _ in range(2):
        child = HarnessSession.objects.create(
            workspace=workspace, organization_id=org.id, parent=child, status="busy"
        )
    model.objects.create(
        organization_id=org.id,
        workspace_id=workspace.id,
        session_id=child.id,
        **({"tool": "exec"} if model is PermissionRequest else {}),
    )
    snapshot = NotificationService().snapshot(user, org.id, device.id)
    assert snapshot["activeCount"] == 2
    assert snapshot["activities"][0]["sessionId"] == str(session.id)
    assert {row["sessionId"]: row["phase"] for row in snapshot["activities"]} == {
        str(session.id): phase,
        str(other.id): "running",
    }


def test_workspace_organization_change_fences_old_notification_scope(setup, device):
    _, _, workspace, session, message = setup
    other = Organization.objects.create(name="Moved workspace", slug="moved-workspace")
    Workspace.objects.filter(pk=workspace.pk).update(organization=other)
    finish(message)
    NotificationOutbox().record_finished(message.id)
    assert ConversationActivityService().source(session.id) is None
    assert not ConversationActivityService().active_rows(
        device.organization_id, device.user_id
    )
    assert not PushDelivery.objects.exists()


def test_new_opt_in_does_not_replay_earlier_completions(setup, device, device_keys):
    org, user, _, _, message = setup
    finish(message)
    service = NotificationService()
    service.register(user, org.id, device.id, DeviceRegistrationIn(platform="ios"))
    service.register(
        user,
        org.id,
        device.id,
        registration(device_keys, live_activities_enabled=False),
    )
    NotificationOutbox().record_finished(message.id)
    assert not PushDelivery.objects.exists()


def test_repair_of_missed_attention_is_repeat_safe(setup, device):
    org, _, workspace, session, _ = setup
    PermissionRequest.objects.create(
        organization_id=org.id,
        workspace_id=workspace.id,
        session_id=session.id,
        tool="exec",
    )
    for _ in range(2):
        for event, data in ConversationActivityService().recent_attention_events():
            NotificationOutbox().record_activity(event, data)
    assert PushDelivery.objects.count() == 1
    assert PushDelivery.objects.get().payload["phase"] == "waiting_for_approval"


def _member_device(setup, device_keys):
    """Another member of the organization and their own registered phone."""
    org = setup[0]
    member = create_user(f"member-{uuid.uuid4().hex[:8]}@example.com")
    Membership.objects.create(user=member, organization=org, role="member")
    phone = NotificationService().register(
        member,
        org.id,
        uuid.uuid4(),
        registration(device_keys, push_handle="member-alert-handle"),
    )
    return member, phone


def _alerted_devices() -> list[uuid.UUID]:
    return list(
        PushDelivery.objects.order_by("created_at").values_list("device_id", flat=True)
    )


def test_member_chats_notify_their_starter_until_the_share_is_revoked(
    setup, device, device_keys
):
    _, _, workspace, session, message = setup
    member, phone = _member_device(setup, device_keys)
    HarnessSession.objects.filter(id=session.id).update(created_by=member)
    Workspace.objects.filter(id=workspace.id).update(sharing=WorkspaceSharing.USE)

    finish(message)
    NotificationOutbox().record_finished(message.id)
    assert _alerted_devices() == [phone.id]

    # Shared for previews only, the chat falls back to the workspace owner.
    Workspace.objects.filter(id=workspace.id).update(sharing=WorkspaceSharing.PREVIEWS)
    later = HarnessMessage.objects.create(session=session, role="assistant", position=2)
    finish(later)
    NotificationOutbox().record_finished(later.id)
    assert _alerted_devices() == [phone.id, device.id]


def _looking(*devices: MobileDevice) -> list[uuid.UUID]:
    """The devices the worker was asked to look at since the last call."""
    due = MobileDevice.objects.filter(
        id__in=[device.id for device in devices], activity_due_at__isnull=False
    )
    ids = list(due.values_list("id", flat=True))
    due.update(activity_due_at=None)
    return ids


def test_a_revoked_share_takes_the_chat_off_its_starters_phone(
    setup, device, device_keys
):
    """The owner hears of the run from now on; the starter still shows it."""
    _, _, _, session, message = setup
    member, phone = _member_device(setup, device_keys)
    HarnessSession.objects.filter(id=session.id).update(created_by=member)
    _looking(device, phone)
    finish(message)
    NotificationOutbox().record_finished(message.id)
    assert _alerted_devices() == [device.id]
    assert set(_looking(device, phone)) == {device.id, phone.id}


def test_every_change_has_the_recipients_devices_looked_at(setup, device, device_keys):
    """Whatever happens to a run, the worker compares its recipient's phones."""
    org, _, _, session, message = setup
    _member, phone = _member_device(setup, device_keys)
    _looking(device, phone)
    outbox = NotificationOutbox()
    status = {"session_id": str(session.id), "status": "busy"}
    request = {"session_id": str(session.id), "request_id": str(uuid.uuid4())}

    outbox.record_activity(frontend_events.HARNESS_SESSION_STATUS, status)
    assert _looking(device, phone) == [device.id]
    outbox.record_activity(frontend_events.HARNESS_TODO_UPDATED, status)
    assert _looking(device, phone) == [device.id]
    outbox.record_activity(frontend_events.HARNESS_QUESTION_REQUIRED, request)
    assert _looking(device, phone) == [device.id]
    outbox.record_activity(
        frontend_events.HARNESS_PERMISSION_REQUIRED, {**request, "decision": "once"}
    )
    assert _looking(device, phone) == [device.id]
    outbox.record_changed(session.id)  # Read or renamed.
    assert _looking(device, phone) == [device.id]
    finish(message)
    outbox.record_finished(message.id)
    assert _looking(device, phone) == [device.id]
    outbox.record_deleted(org.id, phone.user_id)
    assert _looking(device, phone) == [phone.id]


def test_events_of_unknown_conversations_are_ignored(setup, device):
    _looking(device)
    outbox = NotificationOutbox()
    for data in (
        {},
        {"session_id": "not-a-uuid", "status": "busy"},
        {"session_id": str(uuid.uuid4()), "status": "busy"},
        {"session_id": str(setup[3].id)},
    ):
        event = (
            frontend_events.HARNESS_QUESTION_REQUIRED
            if "status" not in data
            else frontend_events.HARNESS_SESSION_STATUS
        )
        outbox.record_activity(event, data)
    outbox.record_changed(uuid.uuid4())
    outbox.record_finished(uuid.uuid4())
    outbox.record_finished(setup[4].id)  # Not finished yet.
    assert _looking(device) == []
    assert not PushDelivery.objects.exists()


def test_nothing_is_recorded_without_a_push_proxy(setup, device, settings):
    _looking(device)
    settings.PUSH_PROXY_URL = ""
    _, _, _, session, message = setup
    finish(message)
    outbox = NotificationOutbox()
    outbox.record_finished(message.id)
    outbox.record_changed(session.id)
    outbox.record_deleted(session.organization_id, device.user_id)
    outbox.record_activity(
        frontend_events.HARNESS_SESSION_STATUS,
        {"session_id": str(session.id), "status": "busy"},
    )
    assert _looking(device) == []
    assert not PushDelivery.objects.exists()


def test_alerts_wait_so_that_a_watching_client_can_read_first(clock, setup, device):
    finish(setup[4])
    NotificationOutbox().record_finished(setup[4].id)
    job = PushDelivery.objects.get()
    assert job.available_at == job.due_at == clock.time + ALERT_GRACE
