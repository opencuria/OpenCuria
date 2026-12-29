"""Tests for harness conversations feed and unread tracking."""

from __future__ import annotations

import uuid
from datetime import timedelta

import pytest
from django.utils import timezone

from apps.accounts.models import APIKeyPermission
from apps.harness.api import common as harness_api
from apps.harness.api import conversations as conversations_api
from apps.harness.api import sessions as sessions_api
from apps.harness.contracts.runs import NewSession
from apps.harness.models.sessions import (
    HarnessMessage,
    HarnessMessageRole,
    HarnessSession,
    HarnessSessionStatus,
)
from apps.harness.permissions.evaluator import PermissionEvaluator
from apps.harness.permissions.service import PermissionService
from apps.harness.repositories.interactions import QuestionRequestRepository
from apps.harness.repositories.messages import HarnessMessageRepository
from apps.harness.repositories.sessions import HarnessSessionRepository
from apps.harness.services import HarnessService
from apps.harness.sessions.conversations import ConversationService
from apps.runners.models.workspaces import Workspace
from common.workspace_sharing import WorkspaceSharing
from tests.apps.harness.support.fakes import FakeProvider, drop_emit, text_step
from tests.apps.harness.support.helpers import api_client
from tests.support.routes import served_by

pytestmark = pytest.mark.django_db
served = served_by(conversations_api, sessions_api)

READ = [APIKeyPermission.HARNESS_READ.value]
RUN = [APIKeyPermission.HARNESS_RUN.value]


@pytest.fixture
def conv_setup(api_setup):
    """Org, users, workspaces, and harness service for conversation tests."""
    service = HarnessService(
        permissions=PermissionService(
            evaluator=PermissionEvaluator(global_rules={"*": "allow"})
        ),
        emit=drop_emit,
        provider_factory=lambda _org: FakeProvider(final=text_step("done")),
    )
    return {**api_setup, "service": service}


@pytest.fixture
def fake_harness_service(conv_setup, monkeypatch):
    """Route API calls through the conversation test service."""
    monkeypatch.setattr(
        harness_api, "resolve_harness_service", lambda: conv_setup["service"]
    )
    return conv_setup["service"]


def _complete_assistant(session_id: uuid.UUID, *, when=None) -> None:
    """Create a completed assistant message for unread calculations."""
    message = HarnessMessageRepository.create(
        session_id=session_id,
        role=HarnessMessageRole.ASSISTANT,
        content="assistant reply",
    )
    HarnessMessageRepository.complete(message)
    if when is not None:
        HarnessMessage.objects.filter(id=message.id).update(completed_at=when)


def test_list_conversations_returns_enriched_fields(conv_setup, fake_harness_service):
    """GET /harness/conversations/ returns session + workspace metadata."""
    session = fake_harness_service.create_session(
        NewSession(
            workspace_id=conv_setup["owned"].id,
            organization_id=conv_setup["org"].id,
            prompt="hello harness",
            model="openrouter/test-model",
            reasoning_effort="high",
        ),
    )
    HarnessSessionRepository.mark_status(session, HarnessSessionStatus.IDLE)
    client = api_client(
        user=conv_setup["owner"], org=conv_setup["org"], permissions=READ
    )
    response = client.get("/api/v1/harness/conversations/")
    assert response.status_code == 200
    body = response.json()
    assert len(body) == 1
    row = body[0]
    assert row["session_id"] == str(session.id)
    assert row["workspace_id"] == str(conv_setup["owned"].id)
    assert row["workspace_name"] == "Owned"
    assert row["title"]
    assert row["status"] == HarnessSessionStatus.IDLE
    assert row["mode"] == "build"
    assert row["agent_name"] == "build"
    assert row["harness_id"] == "native"
    assert row["model"] == "openrouter/test-model"
    assert row["reasoning_effort"] == "high"
    assert row["unread"] is False
    assert row["manual_unread"] is False
    assert row["needs_attention"] is False
    assert row["attention_kind"] == ""
    assert "updated_at" in row
    assert "last_message_at" in row


@pytest.mark.parametrize("harness_id", ["native", "claude", "codex", ""])
def test_list_conversations_service_projects_public_engine(
    conv_setup, fake_harness_service, harness_id: str
) -> None:
    """The shared service owns engine projection without leaking private state."""
    session = HarnessSession.objects.create(
        workspace=conv_setup["owned"],
        organization_id=conv_setup["org"].id,
        harness_id=harness_id,
        engine_state={
            "connection_id": "private-connection",
            "session": {"id": "private-external-session", "open": False},
        },
    )

    rows = ConversationService().list_conversations(
        workspace_ids=[conv_setup["owned"].id],
    )

    assert len(rows) == 1
    assert rows[0]["session_id"] == str(session.id)
    assert rows[0]["harness_id"] == (harness_id or "native")
    assert "private-connection" not in repr(rows)
    assert "private-external-session" not in repr(rows)


def test_list_conversations_scoped_to_owned_workspaces(
    conv_setup, fake_harness_service
):
    """Foreign-owner sessions are excluded from the caller's feed."""
    fake_harness_service.create_session(
        NewSession(
            workspace_id=conv_setup["owned"].id,
            organization_id=conv_setup["org"].id,
            prompt="mine",
        ),
    )
    fake_harness_service.create_session(
        NewSession(
            workspace_id=conv_setup["foreign"].id,
            organization_id=conv_setup["org"].id,
            prompt="theirs",
        ),
    )
    client = api_client(
        user=conv_setup["owner"], org=conv_setup["org"], permissions=READ
    )
    response = client.get("/api/v1/harness/conversations/")
    assert response.status_code == 200
    workspace_ids = {row["workspace_id"] for row in response.json()}
    assert workspace_ids == {str(conv_setup["owned"].id)}


@pytest.mark.parametrize(
    ("sharing", "listed"),
    [
        (WorkspaceSharing.PREVIEWS, False),
        (WorkspaceSharing.USE, True),
        (WorkspaceSharing.MANAGE, True),
    ],
)
def test_list_conversations_covers_workspaces_shared_for_use(
    conv_setup, fake_harness_service, sharing, listed
):
    """Workspaces shared with the caller for use list their chats too."""
    for workspace, prompt in (("owned", "mine"), ("foreign", "theirs")):
        fake_harness_service.create_session(
            NewSession(
                workspace_id=conv_setup[workspace].id,
                organization_id=conv_setup["org"].id,
                prompt=prompt,
            ),
        )
    Workspace.objects.filter(id=conv_setup["foreign"].id).update(sharing=sharing)
    client = api_client(
        user=conv_setup["owner"], org=conv_setup["org"], permissions=READ
    )
    response = client.get("/api/v1/harness/conversations/")
    assert response.status_code == 200
    workspace_ids = {row["workspace_id"] for row in response.json()}
    expected = {conv_setup["owned"].id} | (
        {conv_setup["foreign"].id} if listed else set()
    )
    assert workspace_ids == {str(workspace_id) for workspace_id in expected}


def test_list_conversations_requires_harness_read(conv_setup, fake_harness_service):
    """Missing harness:read returns 403."""
    fake_harness_service.create_session(
        NewSession(
            workspace_id=conv_setup["owned"].id,
            organization_id=conv_setup["org"].id,
            prompt="perm",
        ),
    )
    client = api_client(
        user=conv_setup["owner"], org=conv_setup["org"], permissions=RUN
    )
    response = client.get("/api/v1/harness/conversations/")
    assert response.status_code == 403


def test_unread_when_idle_with_completed_assistant(conv_setup, fake_harness_service):
    """Idle sessions with assistant work and no last_read_at are unread."""
    session = fake_harness_service.create_session(
        NewSession(
            workspace_id=conv_setup["owned"].id,
            organization_id=conv_setup["org"].id,
            prompt="work done",
        ),
    )
    HarnessSessionRepository.mark_status(session, HarnessSessionStatus.IDLE)
    _complete_assistant(session.id)
    client = api_client(
        user=conv_setup["owner"], org=conv_setup["org"], permissions=READ
    )
    response = client.get("/api/v1/harness/conversations/")
    assert response.status_code == 200
    assert response.json()[0]["unread"] is True


def test_unread_false_when_busy(conv_setup, fake_harness_service):
    """Busy sessions are never unread in the dashboard feed."""
    session = fake_harness_service.create_session(
        NewSession(
            workspace_id=conv_setup["owned"].id,
            organization_id=conv_setup["org"].id,
            prompt="running",
        ),
    )
    HarnessSessionRepository.mark_status(session, HarnessSessionStatus.BUSY)
    _complete_assistant(session.id)
    client = api_client(
        user=conv_setup["owner"], org=conv_setup["org"], permissions=READ
    )
    response = client.get("/api/v1/harness/conversations/")
    assert response.json()[0]["unread"] is False


def test_unread_false_after_mark_read(conv_setup, fake_harness_service):
    """Mark-read clears unread until new assistant work arrives."""
    session = fake_harness_service.create_session(
        NewSession(
            workspace_id=conv_setup["owned"].id,
            organization_id=conv_setup["org"].id,
            prompt="read me",
        ),
    )
    HarnessSessionRepository.mark_status(session, HarnessSessionStatus.IDLE)
    completed_at = timezone.now()
    _complete_assistant(session.id, when=completed_at)
    client = api_client(
        user=conv_setup["owner"], org=conv_setup["org"], permissions=READ
    )
    assert client.get("/api/v1/harness/conversations/").json()[0]["unread"] is True

    mark = client.post(f"/api/v1/harness/sessions/{session.id}/read")
    assert mark.status_code == 204
    assert client.get("/api/v1/harness/conversations/").json()[0]["unread"] is False

    later = completed_at + timedelta(seconds=5)
    _complete_assistant(session.id, when=later)
    assert client.get("/api/v1/harness/conversations/").json()[0]["unread"] is True


@pytest.mark.parametrize(
    ("action", "workspace", "permissions", "status"),
    [
        ("read", "owned", RUN, 403),
        ("unread", "owned", RUN, 403),
        ("read", "foreign", READ, 404),
        ("unread", "foreign", READ, 404),
    ],
    ids=["read-run-only", "unread-run-only", "read-foreign", "unread-foreign"],
)
def test_mark_read_state_needs_harness_read_and_an_owned_session(
    conv_setup, fake_harness_service, action, workspace, permissions, status
):
    """Run-only keys and other owners' sessions cannot change the read state."""
    session = fake_harness_service.create_session(
        NewSession(
            workspace_id=conv_setup[workspace].id,
            organization_id=conv_setup["org"].id,
            prompt="perm",
        ),
    )
    client = api_client(
        user=conv_setup["owner"], org=conv_setup["org"], permissions=permissions
    )
    response = client.post(f"/api/v1/harness/sessions/{session.id}/{action}")
    assert response.status_code == status


def test_manual_unread_true_when_busy(conv_setup, fake_harness_service):
    """Explicit unread stays true even while the session is busy."""
    session = fake_harness_service.create_session(
        NewSession(
            workspace_id=conv_setup["owned"].id,
            organization_id=conv_setup["org"].id,
            prompt="running",
        ),
    )
    HarnessSessionRepository.mark_status(session, HarnessSessionStatus.BUSY)
    client = api_client(
        user=conv_setup["owner"], org=conv_setup["org"], permissions=READ
    )
    mark = client.post(f"/api/v1/harness/sessions/{session.id}/unread")
    assert mark.status_code == 204
    row = client.get("/api/v1/harness/conversations/").json()[0]
    assert row["unread"] is True
    assert row["manual_unread"] is True


def test_needs_attention_permission_and_question(conv_setup, fake_harness_service):
    """Pending gates surface needs_attention and attention_kind on the feed."""
    session = fake_harness_service.create_session(
        NewSession(
            workspace_id=conv_setup["owned"].id,
            organization_id=conv_setup["org"].id,
            prompt="gates",
        ),
    )
    client = api_client(
        user=conv_setup["owner"], org=conv_setup["org"], permissions=READ
    )
    row = client.get("/api/v1/harness/conversations/").json()[0]
    assert row["needs_attention"] is False
    assert row["attention_kind"] == ""

    fake_harness_service.permissions.requests.create(
        organization_id=conv_setup["org"].id,
        session_id=session.id,
        workspace_id=conv_setup["owned"].id,
        tool="bash",
        pattern="ls",
        title="$ ls",
    )
    row = client.get("/api/v1/harness/conversations/").json()[0]
    assert row["needs_attention"] is True
    assert row["attention_kind"] == "permission"

    QuestionRequestRepository.create(
        organization_id=conv_setup["org"].id,
        session_id=session.id,
        workspace_id=conv_setup["owned"].id,
        questions=[{"question": "Which one?"}],
    )
    row = client.get("/api/v1/harness/conversations/").json()[0]
    assert row["needs_attention"] is True
    assert row["attention_kind"] == "both"


def test_needs_attention_maps_child_gate_to_root(conv_setup, fake_harness_service):
    """Subagent pending gates mark the root conversation as needing attention."""
    parent = fake_harness_service.create_session(
        NewSession(
            workspace_id=conv_setup["owned"].id,
            organization_id=conv_setup["org"].id,
            prompt="parent",
        ),
    )
    child = HarnessSessionRepository.create(
        workspace_id=conv_setup["owned"].id,
        organization_id=conv_setup["org"].id,
        title="child",
        parent_id=parent.id,
        agent_name="explore",
    )
    QuestionRequestRepository.create(
        organization_id=conv_setup["org"].id,
        session_id=child.id,
        workspace_id=conv_setup["owned"].id,
        questions=[{"question": "Child ask?"}],
    )
    client = api_client(
        user=conv_setup["owner"], org=conv_setup["org"], permissions=READ
    )
    row = client.get("/api/v1/harness/conversations/").json()[0]
    assert row["session_id"] == str(parent.id)
    assert row["needs_attention"] is True
    assert row["attention_kind"] == "question"

    listed = client.get(
        f"/api/v1/workspaces/{conv_setup['owned'].id}/harness/sessions/"
    ).json()
    by_id = {item["id"]: item for item in listed}
    assert by_id[str(parent.id)]["needs_attention"] is True
    assert by_id[str(child.id)]["needs_attention"] is True
    assert by_id[str(child.id)]["attention_kind"] == "question"
    assert HarnessSessionRepository.get_root_id(child) == parent.id
    assert HarnessSessionRepository.get_root_id(parent) == parent.id


def test_list_conversations_orders_by_last_message_at_not_updated_at(
    conv_setup, fake_harness_service
):
    """Opening a chat must not move it above more recently messaged chats."""
    older = fake_harness_service.create_session(
        NewSession(
            workspace_id=conv_setup["owned"].id,
            organization_id=conv_setup["org"].id,
            prompt="older activity",
        ),
    )
    newer = fake_harness_service.create_session(
        NewSession(
            workspace_id=conv_setup["owned"].id,
            organization_id=conv_setup["org"].id,
            prompt="newer activity",
        ),
    )
    now = timezone.now()
    HarnessSession.objects.filter(id=older.id).update(
        last_message_at=now - timedelta(hours=2)
    )
    HarnessSession.objects.filter(id=newer.id).update(
        last_message_at=now - timedelta(minutes=1)
    )
    client = api_client(
        user=conv_setup["owner"], org=conv_setup["org"], permissions=READ
    )
    mark = client.post(f"/api/v1/harness/sessions/{older.id}/read")
    assert mark.status_code == 204
    older.refresh_from_db()
    newer.refresh_from_db()
    assert older.updated_at > newer.updated_at
    rows = client.get("/api/v1/harness/conversations/").json()
    assert [row["session_id"] for row in rows] == [str(newer.id), str(older.id)]


def test_last_message_at_touches_user_create_and_assistant_complete(
    conv_setup, fake_harness_service
):
    """Status changes and assistant shells leave last_message_at alone."""
    session = fake_harness_service.create_session(
        NewSession(
            workspace_id=conv_setup["owned"].id,
            organization_id=conv_setup["org"].id,
            prompt="running",
        ),
    )
    past = timezone.now() - timedelta(minutes=5)
    HarnessSession.objects.filter(id=session.id).update(last_message_at=past)
    frozen = HarnessSession.objects.get(id=session.id).last_message_at

    HarnessSessionRepository.mark_status(session, HarnessSessionStatus.BUSY)
    session.refresh_from_db()
    assert session.last_message_at == frozen

    assistant = HarnessMessageRepository.create(
        session_id=session.id,
        role=HarnessMessageRole.ASSISTANT,
        content="",
    )
    session.refresh_from_db()
    assert session.last_message_at == frozen

    HarnessMessageRepository.complete(assistant)
    session.refresh_from_db()
    assert session.last_message_at > frozen

    after_complete = session.last_message_at
    HarnessMessageRepository.create(
        session_id=session.id,
        role=HarnessMessageRole.USER,
        content="follow up",
    )
    session.refresh_from_db()
    assert session.last_message_at > after_complete
