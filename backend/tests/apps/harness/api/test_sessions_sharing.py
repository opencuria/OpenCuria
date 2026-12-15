"""Harness session REST in workspaces their owner shares with the organization."""

from __future__ import annotations

import json
from typing import Any

import pytest

from apps.accounts.models import APIKeyPermission
from apps.harness.api import conversations as conversations_api
from apps.harness.api import sessions as sessions_api
from apps.harness.models.sessions import HarnessSession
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
