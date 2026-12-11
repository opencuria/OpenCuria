"""REST contract tests for fork and edit (201/202 + 400/403/404/409)."""

from __future__ import annotations

import json
import uuid

import pytest
from django.db.models.signals import pre_delete

from apps.accounts.models import APIKeyPermission
from apps.harness.api import common as harness_api
from apps.harness.api import conversations as conversations_api
from apps.harness.api import sessions as sessions_api
from apps.harness.contracts.runs import NewSession
from apps.harness.models.sessions import HarnessMessage, HarnessSession
from apps.harness.permissions.models import PermissionRequest
from apps.harness.repositories.interactions import QuestionRequestRepository
from apps.harness.repositories.messages import HarnessMessageRepository
from apps.harness.repositories.parts import HarnessPartRepository
from apps.harness.repositories.sessions import HarnessSessionRepository
from apps.harness.services import HarnessService
from apps.organizations.models import Membership
from tests.apps.harness.support.fakes import drop_emit
from tests.apps.harness.support.helpers import api_client
from tests.support.routes import served_by

pytestmark = pytest.mark.django_db(transaction=True)
served = served_by(sessions_api, conversations_api)

RUN = [APIKeyPermission.HARNESS_RUN.value]
READ = [APIKeyPermission.HARNESS_READ.value]


def _seed_two_turns(
    service, setup
) -> tuple[HarnessSession, HarnessMessage, HarnessMessage]:
    """Create one session with two persisted user/assistant turns (sync)."""
    session = service.create_session(
        NewSession(
            workspace_id=setup["owned"].id,
            organization_id=setup["org"].id,
            prompt="first",
        ),
    )
    first_user = HarnessMessageRepository.create(
        session_id=session.id, role="user", content="first"
    )
    HarnessMessageRepository.create(
        session_id=session.id, role="assistant", content="answer one"
    )
    second_user = HarnessMessageRepository.create(
        session_id=session.id, role="user", content="second"
    )
    HarnessMessageRepository.create(
        session_id=session.id, role="assistant", content="answer two"
    )
    return session, first_user, second_user


def _seed_one_turn(service, setup) -> tuple[HarnessSession, HarnessMessage]:
    """Create one session with a single persisted user turn (sync)."""
    session = service.create_session(
        NewSession(
            workspace_id=setup["owned"].id,
            organization_id=setup["org"].id,
            prompt="first",
        ),
    )
    user_msg = HarnessMessageRepository.create(
        session_id=session.id, role="user", content="first"
    )
    return session, user_msg


# -- fork ------------------------------------------------------------------


def test_fork_user_message_is_400(api_setup, fake_harness_service):
    """REST forks reject user-message cutoffs."""
    session, only_user = _seed_one_turn(fake_harness_service, api_setup)
    client = api_client(user=api_setup["owner"], org=api_setup["org"], permissions=RUN)
    response = client.post(
        f"/api/v1/harness/sessions/{session.id}/fork",
        data=json.dumps({"message_id": str(only_user.id)}),
        content_type="application/json",
    )
    assert response.status_code == 400
    assert "assistant answer" in response.json()["detail"]


def test_fork_full_copy_without_message_id(api_setup, fake_harness_service):
    """Omitting message_id copies the full history."""
    session, _, _ = _seed_two_turns(fake_harness_service, api_setup)
    client = api_client(user=api_setup["owner"], org=api_setup["org"], permissions=RUN)
    response = client.post(
        f"/api/v1/harness/sessions/{session.id}/fork",
        data=json.dumps({}),
        content_type="application/json",
    )
    assert response.status_code == 201, response.content[:500]
    read_client = api_client(
        user=api_setup["owner"], org=api_setup["org"], permissions=READ
    )
    timeline = read_client.get(
        f"/api/v1/harness/sessions/{response.json()['id']}/timeline"
    )
    assert timeline.status_code == 200
    assert len(timeline.json()["messages"]) == 4


def test_fork_child_session_is_400(api_setup, fake_harness_service):
    """Forking a subagent child session is a validation error."""
    parent, _ = _seed_one_turn(fake_harness_service, api_setup)
    child = fake_harness_service.create_session(
        NewSession(
            workspace_id=api_setup["owned"].id,
            organization_id=api_setup["org"].id,
            prompt="child",
            parent_id=parent.id,
        ),
    )
    client = api_client(user=api_setup["owner"], org=api_setup["org"], permissions=RUN)
    response = client.post(
        f"/api/v1/harness/sessions/{child.id}/fork",
        data=json.dumps({}),
        content_type="application/json",
    )
    assert response.status_code == 400
    assert "subagent" in response.json()["detail"].lower()


def test_fork_unknown_message_id_is_400(api_setup, fake_harness_service):
    """A cutoff message from another session is a validation error."""
    session, _ = _seed_one_turn(fake_harness_service, api_setup)
    other, _ = _seed_one_turn(fake_harness_service, api_setup)
    orphan = HarnessMessageRepository.create(
        session_id=other.id, role="user", content="elsewhere"
    )
    client = api_client(user=api_setup["owner"], org=api_setup["org"], permissions=RUN)
    response = client.post(
        f"/api/v1/harness/sessions/{session.id}/fork",
        data=json.dumps({"message_id": str(orphan.id)}),
        content_type="application/json",
    )
    assert response.status_code == 400


def test_fork_foreign_workspace_is_404(api_setup, fake_harness_service):
    """Owner scoping: forking another user's session reads as not found."""
    foreign_session = fake_harness_service.create_session(
        NewSession(
            workspace_id=api_setup["foreign"].id,
            organization_id=api_setup["org"].id,
            prompt="foreign",
        ),
    )
    client = api_client(user=api_setup["owner"], org=api_setup["org"], permissions=RUN)
    response = client.post(
        f"/api/v1/harness/sessions/{foreign_session.id}/fork",
        data=json.dumps({}),
        content_type="application/json",
    )
    assert response.status_code == 404


def test_fork_needs_run_permission(api_setup, fake_harness_service):
    """A read-only key cannot fork (403)."""
    session, _ = _seed_one_turn(fake_harness_service, api_setup)
    client = api_client(user=api_setup["owner"], org=api_setup["org"], permissions=READ)
    response = client.post(
        f"/api/v1/harness/sessions/{session.id}/fork",
        data=json.dumps({}),
        content_type="application/json",
    )
    assert response.status_code == 403
    assert response.json()["code"] == "permission_denied"


# -- edit ------------------------------------------------------------------


def test_edit_returns_202_and_reruns(api_setup, fake_harness_service):
    """POST edit truncates the suffix and returns the busy session (202)."""
    session, first_user, _ = _seed_two_turns(fake_harness_service, api_setup)
    client = api_client(user=api_setup["owner"], org=api_setup["org"], permissions=RUN)
    response = client.post(
        f"/api/v1/harness/sessions/{session.id}/messages/{first_user.id}/edit",
        data=json.dumps({"prompt": "first edited"}),
        content_type="application/json",
    )
    assert response.status_code == 202, response.content[:500]
    body = response.json()
    assert body["id"] == str(session.id)
    assert body["status"] in ("busy", "idle")

    stored = HarnessMessageRepository.list_for_session(session.id)
    user_contents = [m.content for m in stored if m.role == "user"]
    assert user_contents[0] == "first edited"
    assert "second" not in user_contents


@pytest.mark.parametrize(
    "failure", ["reservation", "provider_turn", "history", "commit"]
)
def test_edit_admission_failure_preserves_existing_state(
    api_setup, fake_harness_service, monkeypatch, failure
):
    """Later admission failures preserve messages, parts, children and gates too."""
    service = fake_harness_service
    session, _, _ = _seed_two_turns(service, api_setup)
    child = service.create_session(
        NewSession(
            workspace_id=session.workspace_id,
            organization_id=session.organization_id,
            prompt="child",
            parent_id=session.id,
        ),
    )
    messages = HarnessMessageRepository.list_for_session(session.id)
    HarnessPartRepository.create(
        message_id=messages[-1].id,
        type="subtask",
        state="completed",
        meta={"child_session_id": str(child.id)},
    )
    permission = PermissionRequest.objects.create(
        organization_id=session.organization_id,
        session_id=session.id,
        message_id=messages[-1].id,
        tool="bash",
        pattern="keep",
    )
    question = QuestionRequestRepository.create(
        organization_id=session.organization_id,
        session_id=session.id,
        message_id=messages[-1].id,
        questions=[{"question": "Keep?"}],
    )
    before_messages = list(session.messages.order_by("position").values())
    before_parts = list(
        HarnessPartRepository.model.objects.filter(message__session=session)
        .order_by("message__position", "position")
        .values()
    )
    session.refresh_from_db()
    option_fields = (
        "title",
        "mode",
        "agent_name",
        "model",
        "reasoning_effort",
        "skill_ids",
        "summary",
        "last_message_at",
        "updated_at",
    )
    before_options = tuple(getattr(session, field) for field in option_fields)
    original_reserve = HarnessSessionRepository.reserve_run

    def reserve(session_id, **kwargs):
        # Exercise the real DB admission fences after initial API authorization.
        if failure == "reservation":
            HarnessSessionRepository.model.objects.filter(id=session_id).update(
                status="busy"
            )
        admitted = original_reserve(session_id, **kwargs)
        if failure == "provider_turn":
            Membership.objects.filter(
                organization=api_setup["org"], user=api_setup["owner"]
            ).delete()
        return admitted

    monkeypatch.setattr(HarnessSessionRepository, "reserve_run", reserve)
    if failure == "history":

        async def fail_history(*args, **kwargs):
            raise ValueError("History preparation failed")

        monkeypatch.setattr(service.history, "build", fail_history)

    def fail_delete(sender, instance, **kwargs):
        # This fires inside the real edit transaction, after gate/child updates.
        if failure == "commit" and instance.id == messages[0].id:
            raise ValueError("Edit commit failed")

    pre_delete.connect(fail_delete, sender=HarnessMessageRepository.model)
    try:
        client = api_client(
            user=api_setup["owner"], org=api_setup["org"], permissions=RUN
        )
        response = client.post(
            f"/api/v1/harness/sessions/{session.id}/messages/{messages[0].id}/edit",
            data=json.dumps({"prompt": "edited", "mode": "plan", "model": "changed"}),
            content_type="application/json",
        )
    finally:
        pre_delete.disconnect(fail_delete, sender=HarnessMessageRepository.model)
    assert response.status_code == (409 if failure == "reservation" else 400), (
        response.content[:500]
    )
    if failure == "provider_turn":
        assert (
            "no longer has active organization membership" in response.json()["detail"]
        )
    assert list(session.messages.order_by("position").values()) == before_messages
    assert (
        list(
            HarnessPartRepository.model.objects.filter(message__session=session)
            .order_by("message__position", "position")
            .values()
        )
        == before_parts
    )
    assert HarnessSessionRepository.get_by_id(child.id) is not None
    for gate in (permission, question):
        gate.refresh_from_db()
        assert gate.status == "pending"
    session.refresh_from_db()
    assert tuple(getattr(session, field) for field in option_fields) == before_options
    assert not service.is_running(session.id)


def test_edit_while_busy_is_409(api_setup, monkeypatch, busy_run):
    """Editing a session with an active run is rejected with 409."""
    service = HarnessService(emit=drop_emit)
    monkeypatch.setattr(harness_api, "resolve_harness_service", lambda: service)
    session = service.create_session(
        NewSession(
            workspace_id=api_setup["owned"].id,
            organization_id=api_setup["org"].id,
            prompt="first",
        ),
    )
    user_msg = HarnessMessageRepository.create(
        session_id=session.id, role="user", content="first"
    )
    busy_run(service, session.id)
    client = api_client(user=api_setup["owner"], org=api_setup["org"], permissions=RUN)
    response = client.post(
        f"/api/v1/harness/sessions/{session.id}/messages/{user_msg.id}/edit",
        data=json.dumps({"prompt": "edited"}),
        content_type="application/json",
    )
    assert response.status_code == 409


def test_edit_assistant_message_is_400(api_setup, fake_harness_service):
    """Assistant message ids cannot be edited (400)."""
    session, _, _ = _seed_two_turns(fake_harness_service, api_setup)
    assistant = next(
        m
        for m in HarnessMessageRepository.list_for_session(session.id)
        if m.role == "assistant"
    )
    client = api_client(user=api_setup["owner"], org=api_setup["org"], permissions=RUN)
    response = client.post(
        f"/api/v1/harness/sessions/{session.id}/messages/{assistant.id}/edit",
        data=json.dumps({"prompt": "edited"}),
        content_type="application/json",
    )
    assert response.status_code == 400


def test_edit_empty_prompt_is_400(api_setup, fake_harness_service):
    """Blank edit prompts are a validation error (nothing truncated)."""
    session, only_user = _seed_one_turn(fake_harness_service, api_setup)
    client = api_client(user=api_setup["owner"], org=api_setup["org"], permissions=RUN)
    response = client.post(
        f"/api/v1/harness/sessions/{session.id}/messages/{only_user.id}/edit",
        data=json.dumps({"prompt": "   "}),
        content_type="application/json",
    )
    assert response.status_code == 400
    assert len(HarnessMessageRepository.list_for_session(session.id)) == 1


def test_edit_unknown_message_is_404(api_setup, fake_harness_service):
    """A message id outside the session reads as not found."""
    session, _ = _seed_one_turn(fake_harness_service, api_setup)
    client = api_client(user=api_setup["owner"], org=api_setup["org"], permissions=RUN)
    response = client.post(
        f"/api/v1/harness/sessions/{session.id}/messages/{uuid.uuid4()}/edit",
        data=json.dumps({"prompt": "edited"}),
        content_type="application/json",
    )
    assert response.status_code == 404


def test_edit_child_session_is_400(api_setup, fake_harness_service):
    """Users cannot edit messages inside a subagent child session."""
    parent, _ = _seed_one_turn(fake_harness_service, api_setup)
    child = fake_harness_service.create_session(
        NewSession(
            workspace_id=api_setup["owned"].id,
            organization_id=api_setup["org"].id,
            prompt="child",
            parent_id=parent.id,
        ),
    )
    child_msg = HarnessMessageRepository.create(
        session_id=child.id, role="user", content="child prompt"
    )
    client = api_client(user=api_setup["owner"], org=api_setup["org"], permissions=RUN)
    response = client.post(
        f"/api/v1/harness/sessions/{child.id}/messages/{child_msg.id}/edit",
        data=json.dumps({"prompt": "edited"}),
        content_type="application/json",
    )
    assert response.status_code == 400
    assert "subagent" in response.json()["detail"].lower()


def test_edit_foreign_workspace_is_404(api_setup, fake_harness_service):
    """Owner scoping: editing another user's session reads as not found."""
    foreign_session = fake_harness_service.create_session(
        NewSession(
            workspace_id=api_setup["foreign"].id,
            organization_id=api_setup["org"].id,
            prompt="foreign",
        ),
    )
    foreign_msg = HarnessMessageRepository.create(
        session_id=foreign_session.id, role="user", content="foreign prompt"
    )
    client = api_client(user=api_setup["owner"], org=api_setup["org"], permissions=RUN)
    response = client.post(
        f"/api/v1/harness/sessions/{foreign_session.id}/messages/{foreign_msg.id}/edit",
        data=json.dumps({"prompt": "edited"}),
        content_type="application/json",
    )
    assert response.status_code == 404


def test_edit_needs_run_permission(api_setup, fake_harness_service):
    """A read-only key cannot edit messages (403)."""
    session, only_user = _seed_one_turn(fake_harness_service, api_setup)
    client = api_client(user=api_setup["owner"], org=api_setup["org"], permissions=READ)
    response = client.post(
        f"/api/v1/harness/sessions/{session.id}/messages/{only_user.id}/edit",
        data=json.dumps({"prompt": "edited"}),
        content_type="application/json",
    )
    assert response.status_code == 403
    assert response.json()["code"] == "permission_denied"
