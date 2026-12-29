"""Harness session REST in workspaces their owner shares with the organization."""

from __future__ import annotations

import json
from typing import Any

import pytest

from apps.accounts.models import APIKeyPermission
from apps.harness.api import conversations as conversations_api
from apps.harness.api import sessions as sessions_api
from apps.harness.models.interactions import QuestionRequest
from apps.harness.models.sessions import HarnessMessage, HarnessSession
from apps.harness.permissions.models import PermissionRequest
from apps.harness.repositories.engine_runs import HarnessRunRepository
from apps.runners.models.workspaces import Workspace
from common.workspace_sharing import WorkspaceSharing
from tests.apps.harness.support.helpers import api_client, create_session
from tests.support.routes import served_by

pytestmark = pytest.mark.django_db(transaction=True)
served = served_by(sessions_api, conversations_api)

READ_RUN = [
    APIKeyPermission.HARNESS_READ.value,
    APIKeyPermission.HARNESS_RUN.value,
]
GATES = [APIKeyPermission.HARNESS_PERMISSIONS.value]


def share(setup: dict[str, Any], sharing: WorkspaceSharing) -> None:
    """Share the owner's workspace with every member of the organization."""
    Workspace.objects.filter(id=setup["owned"].id).update(sharing=sharing)


def member_client(setup: dict[str, Any]):
    """The other member of the organization, who does not own the workspace."""
    return api_client(user=setup["stranger"], org=setup["org"], permissions=READ_RUN)


def sessions_url(setup: dict[str, Any]) -> str:
    return f"/api/v1/workspaces/{setup['owned'].id}/harness/sessions/"


@pytest.mark.parametrize("sharing", [WorkspaceSharing.USE, WorkspaceSharing.MANAGE])
def test_members_prompt_list_and_read_chats_of_workspaces_shared_for_use(
    api_setup, fake_harness_service, sharing
):
    share(api_setup, sharing)
    owners = create_session(api_setup["owned"], created_by_id=api_setup["owner"].id)
    client = member_client(api_setup)

    created = client.post(
        sessions_url(api_setup),
        data=json.dumps({"prompt": "hello", "agent_name": "build", "mode": "build"}),
        content_type="application/json",
    )
    assert created.status_code == 201, created.content[:500]
    mine = HarnessSession.objects.get(id=created.json()["id"])
    assert (mine.workspace_id, mine.created_by_id) == (
        api_setup["owned"].id,
        api_setup["stranger"].id,
    )

    listed = client.get(sessions_url(api_setup))
    assert listed.status_code == 200
    assert {row["id"] for row in listed.json()} >= {str(owners.id), str(mine.id)}
    timeline = client.get(f"/api/v1/harness/sessions/{owners.id}/timeline")
    assert timeline.status_code == 200


@pytest.mark.parametrize(
    "sharing", [WorkspaceSharing.PRIVATE, WorkspaceSharing.PREVIEWS]
)
def test_members_without_use_find_no_chats(api_setup, fake_harness_service, sharing):
    share(api_setup, sharing)
    owners = create_session(api_setup["owned"], created_by_id=api_setup["owner"].id)
    client = member_client(api_setup)

    assert client.get(sessions_url(api_setup)).status_code == 404
    created = client.post(
        sessions_url(api_setup),
        data=json.dumps({"prompt": "hello"}),
        content_type="application/json",
    )
    assert created.status_code == 404
    timeline = client.get(f"/api/v1/harness/sessions/{owners.id}/timeline")
    assert timeline.status_code == 404
    assert client.delete(f"/api/v1/harness/sessions/{owners.id}").status_code == 404
    assert HarnessSession.objects.filter(workspace=api_setup["owned"]).count() == 1


def test_members_who_use_a_workspace_delete_only_their_own_chats(
    api_setup, fake_harness_service
):
    share(api_setup, WorkspaceSharing.USE)
    owners = create_session(api_setup["owned"], created_by_id=api_setup["owner"].id)
    theirs = create_session(api_setup["owned"], created_by_id=api_setup["stranger"].id)
    client = member_client(api_setup)

    refused = client.delete(f"/api/v1/harness/sessions/{owners.id}")
    assert refused.status_code == 403
    assert refused.json()["code"] == "authentication_error"
    assert HarnessSession.objects.filter(id=owners.id).exists()
    deleted = client.delete(f"/api/v1/harness/sessions/{theirs.id}")
    assert deleted.status_code == 204
    assert not HarnessSession.objects.filter(id=theirs.id).exists()


def test_managers_and_the_owner_delete_any_chat_of_the_workspace(
    api_setup, fake_harness_service
):
    share(api_setup, WorkspaceSharing.MANAGE)
    owners = create_session(api_setup["owned"], created_by_id=api_setup["owner"].id)
    theirs = create_session(api_setup["owned"], created_by_id=api_setup["stranger"].id)
    owner = api_client(
        user=api_setup["owner"], org=api_setup["org"], permissions=READ_RUN
    )

    by_manager = member_client(api_setup).delete(
        f"/api/v1/harness/sessions/{owners.id}"
    )
    assert by_manager.status_code == 204
    by_owner = owner.delete(f"/api/v1/harness/sessions/{theirs.id}")
    assert by_owner.status_code == 204
    assert not HarnessSession.objects.filter(workspace=api_setup["owned"]).exists()


@pytest.mark.parametrize(
    ("kind", "answer", "decision"),
    [
        ("permissions", {"response": "always"}, "approved"),
        ("questions", {"answers": ["yes"]}, "answered"),
    ],
)
def test_only_the_member_whose_run_asks_answers_it(
    api_setup, fake_harness_service, kind, answer, decision
):
    """The run works with that member's rights, whoever else uses the chat."""
    share(api_setup, WorkspaceSharing.MANAGE)
    chat = create_session(api_setup["owned"], created_by_id=api_setup["owner"].id)
    message = HarnessMessage.objects.create(session=chat, role="assistant")
    HarnessRunRepository.create_attempt(
        session_id=chat.id,
        assistant_message_id=message.id,
        user_id=api_setup["stranger"].id,
    )
    gate: PermissionRequest | QuestionRequest
    asked = {
        "organization_id": api_setup["org"].id,
        "workspace_id": api_setup["owned"].id,
        "session_id": chat.id,
        "message_id": message.id,
    }
    if kind == "permissions":
        gate = PermissionRequest.objects.create(**asked, tool="bash", pattern="ls")
    else:
        gate = QuestionRequest.objects.create(**asked, questions=[{"question": "?"}])

    def respond(user):
        return api_client(user=user, org=api_setup["org"], permissions=GATES).post(
            f"/api/v1/harness/sessions/{chat.id}/{kind}/{gate.id}",
            data=json.dumps(answer),
            content_type="application/json",
        )

    # Not even the chat's starter, who owns the workspace.
    refused = respond(api_setup["owner"])
    assert refused.status_code == 403
    assert "started this run" in refused.json()["detail"]
    gate.refresh_from_db()
    assert gate.status == "pending"

    assert respond(api_setup["stranger"]).status_code == 200
    gate.refresh_from_db()
    assert gate.status == decision
