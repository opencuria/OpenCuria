"""Characterize the harness state consumed by native notification delivery."""

import asyncio
import uuid
from datetime import timedelta
from unittest.mock import AsyncMock

import pytest
from django.utils import timezone

from apps.accounts.tests.factories import create_user
from apps.harness.models.interactions import QuestionRequest
from apps.harness.models.sessions import HarnessMessage, HarnessSession
from apps.harness.permissions.models import PermissionRequest
from apps.harness.sessions.activity import ConversationActivityService
from apps.notifications.models import PushDelivery
from apps.notifications.services.outbox import NotificationOutbox
from apps.notifications.services.worker import NotificationWorker

pytestmark = pytest.mark.django_db


def test_source_selects_latest_assistant_and_hides_non_root_completions(setup):
    org, _, workspace, session, first = setup
    latest = HarnessMessage.objects.create(
        session=session, role="assistant", position=2
    )
    user_message = HarnessMessage.objects.create(
        session=session, role="user", position=3
    )
    child = HarnessSession.objects.create(
        workspace=workspace, organization_id=org.id, parent=session
    )
    child_message = HarnessMessage.objects.create(session=child, role="assistant")

    latest_source = ConversationActivityService().source(session.id)
    first_source = ConversationActivityService().message_source(first.id)
    assert latest_source is not None
    assert latest_source[1] is not None
    assert latest_source[1].id == latest.id
    assert first_source is not None
    assert first_source[1] is not None
    assert first_source[1].id == first.id
    assert ConversationActivityService().source(child.id) is None
    assert ConversationActivityService().source(uuid.uuid4()) is None
    assert ConversationActivityService().message_source(user_message.id) is None
    assert ConversationActivityService().message_source(child_message.id) is None
    assert ConversationActivityService().message_source(uuid.uuid4()) is None


def test_root_resolution_has_no_depth_cap_and_rejects_cycles(setup):
    org, _, workspace, root, _ = setup
    child = root
    for _ in range(12):
        child = HarnessSession.objects.create(
            workspace=workspace, organization_id=org.id, parent=child
        )
    assert ConversationActivityService().root_id(child.id) == root.id
    assert ConversationActivityService().root_id(uuid.uuid4()) is None
    HarnessSession.objects.filter(id=root.id).update(parent=child)
    assert ConversationActivityService().root_id(child.id) is None


def test_active_rows_use_busy_descendant_gates_and_permission_priority(setup):
    org, user, workspace, session, message = setup
    activity = ConversationActivityService()
    child = HarnessSession.objects.create(
        workspace=workspace, organization_id=org.id, parent=session, status="idle"
    )
    QuestionRequest.objects.create(
        organization_id=org.id, workspace_id=workspace.id, session_id=child.id
    )
    assert activity.active_rows(org.id, user.id)[0].phase == "running"
    HarnessSession.objects.filter(id=child.id).update(status="busy")
    assert activity.active_rows(org.id, user.id)[0].phase == "waiting_for_input"
    PermissionRequest.objects.create(
        organization_id=org.id,
        workspace_id=workspace.id,
        session_id=child.id,
        tool="exec",
    )
    assert activity.active_rows(org.id, user.id)[0].phase == "waiting_for_approval"
    HarnessMessage.objects.filter(id=message.id).update(completed_at=timezone.now())
    assert activity.active_rows(org.id, user.id) == []
    HarnessMessage.objects.create(session=session, role="assistant", position=2)
    assert activity.active_rows(org.id, user.id)[0].conversation.id == session.id


def test_finished_rows_are_unread_latest_turns_most_recent_first(setup):
    org, user, workspace, session, message = setup
    activity = ConversationActivityService()
    now = timezone.now()
    since = now - timedelta(minutes=30)
    HarnessMessage.objects.filter(id=message.id).update(
        completed_at=now - timedelta(minutes=5), finish="error", error="failed"
    )
    later = HarnessSession.objects.create(
        workspace=workspace, organization_id=org.id, title="Later", status="idle"
    )
    HarnessMessage.objects.create(
        session=later, role="assistant", completed_at=now, finish="aborted"
    )
    old = HarnessSession.objects.create(workspace=workspace, organization_id=org.id)
    HarnessMessage.objects.create(session=old, role="assistant", completed_at=since)
    child = HarnessSession.objects.create(
        workspace=workspace, organization_id=org.id, parent=session
    )
    HarnessMessage.objects.create(session=child, role="assistant", completed_at=now)

    rows = activity.finished_rows(org.id, user.id, since=since)
    assert [(row.conversation.id, row.phase) for row in rows] == [
        (later.id, "interrupted"),
        (session.id, "error"),
    ]
    assert rows[1].finished_at == now - timedelta(minutes=5)
    stranger = create_user("stranger@example.com")
    assert activity.finished_rows(org.id, stranger.id, since=since) == []

    # Read after it finished: off the list. Read before: still unread.
    HarnessSession.objects.filter(id=later.id).update(last_read_at=now)
    HarnessSession.objects.filter(id=session.id).update(
        last_read_at=now - timedelta(minutes=6)
    )
    assert [
        row.conversation.id
        for row in activity.finished_rows(org.id, user.id, since=since)
    ] == [session.id]
    # A new turn makes it a running row instead.
    HarnessMessage.objects.create(session=session, role="assistant", position=2)
    assert activity.finished_rows(org.id, user.id, since=since) == []
    assert activity.active_rows(org.id, user.id)[0].conversation.id == session.id


@pytest.mark.parametrize(
    ("model", "phase"),
    [
        (PermissionRequest, "waiting_for_approval"),
        (QuestionRequest, "waiting_for_input"),
    ],
)
def test_pending_gate_requires_exact_scope_and_pending_state(setup, model, phase):
    org, _, workspace, session, _ = setup
    gate = model.objects.create(
        organization_id=org.id,
        workspace_id=workspace.id,
        session_id=session.id,
        **({"tool": "exec"} if model is PermissionRequest else {}),
    )
    check = ConversationActivityService().pending_gate
    assert check(str(gate.id), phase, org.id, str(workspace.id))
    assert not check(str(gate.id), phase, uuid.uuid4(), str(workspace.id))
    assert not check(str(gate.id), phase, org.id, str(uuid.uuid4()))
    assert not check("invalid", phase, org.id, str(workspace.id))
    assert not check(str(gate.id), phase, org.id, "invalid")
    model.objects.filter(id=gate.id).update(status="resolved")
    assert not check(str(gate.id), phase, org.id, str(workspace.id))


def test_repair_limits_completion_and_attention_history(setup):
    org, _, workspace, session, message = setup
    old = timezone.now() - timedelta(minutes=16)
    HarnessMessage.objects.filter(id=message.id).update(completed_at=old)
    recent = HarnessMessage.objects.create(
        session=session, role="assistant", position=2, completed_at=timezone.now()
    )
    child = HarnessSession.objects.create(
        workspace=workspace, organization_id=org.id, parent=session, status="busy"
    )
    HarnessMessage.objects.create(
        session=child, role="assistant", completed_at=timezone.now()
    )
    permission = PermissionRequest.objects.create(
        organization_id=org.id,
        workspace_id=workspace.id,
        session_id=child.id,
        tool="exec",
    )
    question = QuestionRequest.objects.create(
        organization_id=org.id, workspace_id=workspace.id, session_id=session.id
    )
    assert ConversationActivityService().recent_completions() == [recent.id]
    assert ConversationActivityService().recent_attention_events() == [
        (
            "harness.permission_required",
            {"request_id": str(permission.id), "session_id": str(child.id)},
        ),
        (
            "harness.question_required",
            {"request_id": str(question.id), "session_id": str(session.id)},
        ),
    ]
    PermissionRequest.objects.filter(id=permission.id).update(created_at=old)
    HarnessSession.objects.filter(id=session.id).update(status="idle")
    assert ConversationActivityService().recent_attention_events() == []


@pytest.mark.parametrize(
    ("finish", "error", "phase"),
    [
        ("abort", "error", "interrupted"),
        ("aborted", "error", "interrupted"),
        ("cancelled", "error", "interrupted"),
        ("interrupted", "error", "interrupted"),
        ("error", "", "error"),
        ("stop", "error", "error"),
        ("stop", "", "completed"),
    ],
)
def test_completion_outcomes_preserve_abort_precedence(setup, finish, error, phase):
    message = setup[4]
    completed_at = timezone.now()
    HarnessMessage.objects.filter(id=message.id).update(
        finish=finish, error=error, completed_at=completed_at
    )
    source = ConversationActivityService().message_source(message.id)
    assert source is not None
    _, assistant = source
    assert assistant is not None
    assert assistant.phase == phase
    assert assistant.completed_at == completed_at


@pytest.mark.django_db(transaction=True)
def test_worker_repairs_missed_harness_events_through_activity_service(setup, device):
    org, _, workspace, session, message = setup
    HarnessMessage.objects.filter(id=message.id).update(completed_at=timezone.now())
    question = QuestionRequest.objects.create(
        organization_id=org.id, workspace_id=workspace.id, session_id=session.id
    )
    delivery = AsyncMock()
    delivery.process_one.side_effect = asyncio.CancelledError
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(NotificationWorker._run(NotificationOutbox(), delivery))
    assert set(
        PushDelivery.objects.filter(device=device, kind="alert").values_list(
            "event_key", flat=True
        )
    ) == {f"finished:{message.id}", f"gate:{question.id}:waiting_for_input"}
