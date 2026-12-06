"""Harness session REST contracts: auth, scope, key permissions, modes and notices."""

from __future__ import annotations

import json
import uuid
from typing import Any

import pytest

from apps.accounts.models import APIKeyPermission
from apps.harness.api import common as harness_api
from apps.harness.models.sessions import HarnessSession
from apps.harness.permissions.evaluator import PermissionEvaluator
from apps.harness.permissions.service import PermissionService
from apps.harness.providers.base import Delta, Usage
from apps.harness.repositories.messages import HarnessMessageRepository
from apps.harness.services import HarnessService
from apps.harness.tests.fakes import FakeProvider, drop_emit
from apps.harness.tests.helpers import api_client
from common.exceptions import ServiceUnavailableError

pytestmark = pytest.mark.django_db(transaction=True)

READ = [APIKeyPermission.HARNESS_READ.value]
RUN = [APIKeyPermission.HARNESS_RUN.value]
PERMS = [APIKeyPermission.HARNESS_PERMISSIONS.value]


def test_create_session_returns_busy_without_waiting(api_setup, monkeypatch):
    """POST sessions returns immediately with busy status (fire-and-forget)."""
    import asyncio as _asyncio

    class SlowProvider(FakeProvider):
        async def chat_stream(self, model, messages, tools, opts=None):
            await _asyncio.sleep(2)
            yield Delta(text="slow", usage=Usage(1, 1, 2))

    service = HarnessService(
        permissions=PermissionService(
            evaluator=PermissionEvaluator(global_rules={"*": "allow"})
        ),
        emit=drop_emit,
        provider_factory=lambda _org: SlowProvider(),
    )
    monkeypatch.setattr(harness_api, "resolve_harness_service", lambda: service)
    client = api_client(user=api_setup["owner"], org=api_setup["org"], permissions=RUN)
    response = client.post(
        f"/api/v1/workspaces/{api_setup['owned'].id}/harness/sessions/",
        data=json.dumps({"prompt": "hello", "agent_name": "build", "mode": "build"}),
        content_type="application/json",
    )
    assert response.status_code == 201, response.content[:500]
    body = response.json()
    assert body["status"] == "busy"


def test_create_session_invalid_mode_is_400(api_setup, fake_harness_service):
    """Unknown mode/agent is a validation error, not a 500."""
    client = api_client(user=api_setup["owner"], org=api_setup["org"], permissions=RUN)
    response = client.post(
        f"/api/v1/workspaces/{api_setup['owned'].id}/harness/sessions/",
        data=json.dumps({"prompt": "hi", "mode": "turbo"}),
        content_type="application/json",
    )
    assert response.status_code == 400


def test_foreign_workspace_is_404(api_setup, fake_harness_service):
    """Owner scoping: another user's workspace reads as not found."""
    client = api_client(user=api_setup["owner"], org=api_setup["org"], permissions=RUN)
    response = client.post(
        f"/api/v1/workspaces/{api_setup['foreign'].id}/harness/sessions/",
        data=json.dumps({"prompt": "hi"}),
        content_type="application/json",
    )
    assert response.status_code == 404


def test_missing_key_permission_is_403(api_setup, fake_harness_service):
    """A key without harness:run cannot create sessions."""
    client = api_client(
        user=api_setup["owner"],
        org=api_setup["org"],
        permissions=[APIKeyPermission.WORKSPACES_READ.value],
    )
    response = client.post(
        f"/api/v1/workspaces/{api_setup['owned'].id}/harness/sessions/",
        data=json.dumps({"prompt": "hi"}),
        content_type="application/json",
    )
    assert response.status_code == 403
    assert response.json()["code"] == "permission_denied"


def test_double_message_is_409_while_busy(api_setup, monkeypatch):
    """A second prompt while busy is rejected with 409 (no provider)."""
    service = HarnessService(emit=drop_emit)
    monkeypatch.setattr(harness_api, "resolve_harness_service", lambda: service)
    session = service.create_session(
        workspace_id=api_setup["owned"].id,
        organization_id=api_setup["org"].id,
        prompt="first",
    )
    # Fake a busy task without running the loop.
    import asyncio as _asyncio

    async def _never() -> None:
        await _asyncio.Event().wait()

    loop = _asyncio.new_event_loop()
    task = loop.create_task(_never())
    service.run_registry.start_execution(str(session.id), task)
    try:
        client = api_client(
            user=api_setup["owner"],
            org=api_setup["org"],
            permissions=RUN,
        )
        response = client.post(
            f"/api/v1/harness/sessions/{session.id}/message",
            data=json.dumps({"prompt": "second"}),
            content_type="application/json",
        )
        assert response.status_code == 409
    finally:
        task.cancel()
        loop.close()


def test_permission_resolve_via_api(api_setup, fake_harness_service):
    """POST .../permissions/{pid} resolves once via the M3 service."""
    run_client = api_client(
        user=api_setup["owner"],
        org=api_setup["org"],
        permissions=RUN + PERMS + READ,
    )
    created = run_client.post(
        f"/api/v1/workspaces/{api_setup['owned'].id}/harness/sessions/",
        data=json.dumps({"prompt": "perm-flow"}),
        content_type="application/json",
    )
    assert created.status_code == 201
    session_id = created.json()["id"]
    session = HarnessSession.objects.get(id=session_id)
    request = fake_harness_service.permissions.requests.create(
        organization_id=api_setup["org"].id,
        session_id=session.id,
        workspace_id=api_setup["owned"].id,
        tool="bash",
        pattern="rm -rf /tmp/x",
        title="$ rm -rf /tmp/x",
    )
    response = run_client.post(
        f"/api/v1/harness/sessions/{session_id}/permissions/{request.id}",
        data=json.dumps({"response": "once"}),
        content_type="application/json",
    )
    assert response.status_code == 200, response.content[:500]
    assert response.json()["decision"] == "allow"


def test_mode_switch_happy_path(api_setup, fake_harness_service):
    """PATCH .../mode switches build->plan on an idle session."""
    session = fake_harness_service.create_session(
        workspace_id=api_setup["owned"].id,
        organization_id=api_setup["org"].id,
        prompt="mode switch",
        mode="build",
    )
    assert session.mode == "build"
    client = api_client(user=api_setup["owner"], org=api_setup["org"], permissions=RUN)
    response = client.patch(
        f"/api/v1/harness/sessions/{session.id}/mode",
        data=json.dumps({"mode": "plan"}),
        content_type="application/json",
    )
    assert response.status_code == 200, response.content[:500]
    body = response.json()
    assert body["mode"] == "plan"
    assert body["agent_name"] == "plan"
    row = HarnessSession.objects.get(id=session.id)
    assert row.mode == "plan"
    assert row.agent_name == "plan"


def test_mode_switch_while_busy_is_409(api_setup, fake_harness_service):
    """Mode switch on a session with an active run is rejected with 409."""
    session = fake_harness_service.create_session(
        workspace_id=api_setup["owned"].id,
        organization_id=api_setup["org"].id,
        prompt="mode busy",
    )
    # Fake a busy task without running the loop.
    import asyncio as _asyncio

    async def _never() -> None:
        await _asyncio.Event().wait()

    loop = _asyncio.new_event_loop()
    task = loop.create_task(_never())
    fake_harness_service.run_registry.start_execution(str(session.id), task)
    try:
        client = api_client(
            user=api_setup["owner"],
            org=api_setup["org"],
            permissions=RUN,
        )
        response = client.patch(
            f"/api/v1/harness/sessions/{session.id}/mode",
            data=json.dumps({"mode": "plan"}),
            content_type="application/json",
        )
        assert response.status_code == 409
    finally:
        task.cancel()
        loop.close()


def test_mode_switch_foreign_workspace_is_404(api_setup, fake_harness_service):
    """Owner scoping: mode switch on another user's session reads as not found."""
    session = fake_harness_service.create_session(
        workspace_id=api_setup["foreign"].id,
        organization_id=api_setup["org"].id,
        prompt="mode foreign",
    )
    client = api_client(user=api_setup["owner"], org=api_setup["org"], permissions=RUN)
    response = client.patch(
        f"/api/v1/harness/sessions/{session.id}/mode",
        data=json.dumps({"mode": "plan"}),
        content_type="application/json",
    )
    assert response.status_code == 404


def test_missing_model_is_explained_and_leaves_no_chat(api_setup, monkeypatch):
    """Without a model or agent default the API names the fix, not an internal id."""
    service = HarnessService(emit=drop_emit)
    monkeypatch.setattr(harness_api, "resolve_harness_service", lambda: service)
    client = api_client(user=api_setup["owner"], org=api_setup["org"], permissions=RUN)
    response = client.post(
        f"/api/v1/workspaces/{api_setup['owned'].id}/harness/sessions/",
        data=json.dumps({"prompt": "no provider"}),
        content_type="application/json",
    )
    assert response.status_code == 400
    body = response.json()
    assert body["code"] == "validation_error"
    assert body["detail"].startswith("No model selected.")
    assert str(api_setup["org"].id) not in body["detail"]
    # The refused first prompt does not leave an empty chat in the sidebar.
    assert not HarnessSession.objects.filter(workspace=api_setup["owned"]).exists()


def test_unavailable_worker_leaves_no_empty_chat(api_setup, monkeypatch):
    """The cleanup must not need the execution worker that refused the run."""
    service = HarnessService(emit=drop_emit)

    async def unavailable(*_args, **_kwargs):
        raise ServiceUnavailableError(
            "Agent execution is unavailable. Try again shortly.",
            code="execution_unavailable",
        )

    monkeypatch.setattr(service, "start_run", unavailable)
    monkeypatch.setattr(service, "delete_session", unavailable)
    monkeypatch.setattr(harness_api, "resolve_harness_service", lambda: service)
    client = api_client(user=api_setup["owner"], org=api_setup["org"], permissions=RUN)

    response = client.post(
        f"/api/v1/workspaces/{api_setup['owned'].id}/harness/sessions/",
        data=json.dumps({"prompt": "worker down"}),
        content_type="application/json",
    )

    assert response.status_code == 503
    assert response.json()["code"] == "execution_unavailable"
    assert not HarnessSession.objects.filter(workspace=api_setup["owned"]).exists()


def test_followup_message_to_subagent_is_400(api_setup, fake_harness_service):
    """Users cannot send follow-up prompts to a subagent child session."""
    parent = fake_harness_service.create_session(
        workspace_id=api_setup["owned"].id,
        organization_id=api_setup["org"].id,
        prompt="parent",
    )
    child = fake_harness_service.create_session(
        workspace_id=api_setup["owned"].id,
        organization_id=api_setup["org"].id,
        prompt="child",
        parent_id=parent.id,
    )
    client = api_client(user=api_setup["owner"], org=api_setup["org"], permissions=RUN)
    response = client.post(
        f"/api/v1/harness/sessions/{child.id}/message",
        data=json.dumps({"prompt": "hello subagent"}),
        content_type="application/json",
    )
    assert response.status_code == 400
    body = response.json()
    assert body["code"] == "validation_error"
    assert "subagent" in body["detail"].lower()


def test_permission_resolve_needs_permission_key(api_setup, fake_harness_service):
    """Resolving without harness:permissions is 403."""
    run_client = api_client(
        user=api_setup["owner"], org=api_setup["org"], permissions=RUN
    )
    created = run_client.post(
        f"/api/v1/workspaces/{api_setup['owned'].id}/harness/sessions/",
        data=json.dumps({"prompt": "perm-403"}),
        content_type="application/json",
    )
    session_id = created.json()["id"]
    session = HarnessSession.objects.get(id=session_id)
    request = fake_harness_service.permissions.requests.create(
        organization_id=api_setup["org"].id,
        session_id=session.id,
        workspace_id=api_setup["owned"].id,
        tool="bash",
        pattern="ls",
    )
    response = run_client.post(
        f"/api/v1/harness/sessions/{session_id}/permissions/{request.id}",
        data=json.dumps({"response": "once"}),
        content_type="application/json",
    )
    assert response.status_code == 403


def test_notice_dismiss_persists_and_shows_in_timeline(api_setup, fake_harness_service):
    """POST notice-dismiss stores the timestamp; GET timeline exposes it."""
    client = api_client(
        user=api_setup["owner"],
        org=api_setup["org"],
        permissions=RUN + READ,
    )
    created = client.post(
        f"/api/v1/workspaces/{api_setup['owned'].id}/harness/sessions/",
        data=json.dumps({"prompt": "hello", "mode": "build", "model": "fake-model"}),
        content_type="application/json",
    )
    assert created.status_code == 201, created.content[:500]
    session_id = created.json()["id"]
    session = HarnessSession.objects.get(id=session_id)
    message = HarnessMessageRepository.create(
        session_id=session.id, role="assistant", content="", model="fake-model"
    )
    HarnessMessageRepository.complete(
        message, finish="aborted", error="aborted by user"
    )

    dismissed = client.post(
        f"/api/v1/harness/sessions/{session_id}/messages/{message.id}/notice-dismiss"
    )
    assert dismissed.status_code == 204, dismissed.content[:500]

    timeline = client.get(f"/api/v1/harness/sessions/{session_id}/timeline")
    assert timeline.status_code == 200, timeline.content[:500]
    dismissed_row = next(
        row for row in timeline.json()["messages"] if row["id"] == str(message.id)
    )
    assert dismissed_row["notice_dismissed_at"] is not None


def test_notice_dismiss_rejects_foreign_message(api_setup, fake_harness_service):
    """Dismissing a message of another session yields 404."""
    client = api_client(
        user=api_setup["owner"],
        org=api_setup["org"],
        permissions=RUN + READ,
    )
    first = client.post(
        f"/api/v1/workspaces/{api_setup['owned'].id}/harness/sessions/",
        data=json.dumps({"prompt": "hello", "mode": "build", "model": "fake-model"}),
        content_type="application/json",
    )
    second = client.post(
        f"/api/v1/workspaces/{api_setup['owned'].id}/harness/sessions/",
        data=json.dumps({"prompt": "world", "mode": "build", "model": "fake-model"}),
        content_type="application/json",
    )
    other_session = HarnessSession.objects.get(id=second.json()["id"])
    other_message = HarnessMessageRepository.create(
        session_id=other_session.id, role="assistant", content=""
    )
    response = client.post(
        f"/api/v1/harness/sessions/{first.json()['id']}/messages/{other_message.id}/notice-dismiss"
    )
    assert response.status_code == 404


def test_start_run_dismisses_prior_notices(api_setup, fake_harness_service):
    """A follow-up send auto-clears older stopped/failed notices."""
    client = api_client(
        user=api_setup["owner"],
        org=api_setup["org"],
        permissions=RUN + READ,
    )
    created = client.post(
        f"/api/v1/workspaces/{api_setup['owned'].id}/harness/sessions/",
        data=json.dumps({"prompt": "hello", "mode": "build", "model": "fake-model"}),
        content_type="application/json",
    )
    session_id = created.json()["id"]
    session = HarnessSession.objects.get(id=session_id)
    old = HarnessMessageRepository.create(
        session_id=session.id, role="assistant", content=""
    )
    HarnessMessageRepository.complete(old, finish="error", error="boom")
    assert old.notice_dismissed_at is None

    sent = client.post(
        f"/api/v1/harness/sessions/{session_id}/message",
        data=json.dumps({"prompt": "again", "model": "fake-model"}),
        content_type="application/json",
    )
    assert sent.status_code == 202, sent.content[:500]
    old.refresh_from_db()
    assert old.notice_dismissed_at is not None


@pytest.mark.parametrize("engine", ["claude", "codex"])
@pytest.mark.parametrize("missing_owner", [False, True])
@pytest.mark.parametrize(
    ("method", "suffix", "payload", "code"),
    [
        ("post", "message", {"prompt": "hello"}, "permission_denied"),
        ("post", "steer", {"prompt": "hello"}, "authentication_error"),
        ("delete", "steer/{id}", None, "authentication_error"),
        ("post", "messages/{id}/edit", {"prompt": "edit"}, "permission_denied"),
        ("post", "permissions/{id}", {"response": "once"}, "permission_denied"),
        ("post", "questions/{id}", {"answers": [["yes"]]}, "permission_denied"),
    ],
)
def test_external_session_actions_preserve_owner_denial_contract(
    api_setup,
    fake_harness_service,
    engine: str,
    missing_owner: bool,
    method: str,
    suffix: str,
    payload: dict[str, Any] | None,
    code: str,
) -> None:
    """Workspace access must not grant access to a session's personal account."""
    session = HarnessSession.objects.create(
        workspace=api_setup["owned"],
        organization_id=api_setup["org"].id,
        harness_id=engine,
        created_by=None if missing_owner else api_setup["stranger"],
    )
    client = api_client(
        user=api_setup["owner"],
        org=api_setup["org"],
        permissions=RUN + PERMS,
    )
    route = suffix.format(id=uuid.uuid4())
    response = getattr(client, method)(
        f"/api/v1/harness/sessions/{session.id}/{route}",
        data=json.dumps(payload) if payload is not None else None,
        content_type="application/json",
    )

    assert response.status_code == 403
    assert response.json() == {
        "detail": "Only the session owner may use its external engine connection",
        "code": code,
    }
    assert HarnessMessageRepository.list_for_session(session.id) == []
