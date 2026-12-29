"""Workspace REST under sharing: who sees, uses and manages a member's workspace."""

from __future__ import annotations

import json
import uuid
from typing import Any
from unittest.mock import AsyncMock

import pytest
from django.test import Client

from apps.plugins.models import Plugin, WorkspacePluginActivation
from apps.runners.api import images as images_api
from apps.runners.api import interactive_sessions as interactive_sessions_api
from apps.runners.api import workspaces as workspaces_api
from apps.runners.models.workspaces import Workspace
from common.workspace_sharing import WorkspaceSharing
from tests.apps.runners.factories import (
    api_client,
    create_env_credential,
    create_member,
    create_org,
    create_runner,
    create_workspace,
)
from tests.support.routes import served_by

pytestmark = pytest.mark.django_db
served = served_by(workspaces_api, images_api, interactive_sessions_api)

#: Each route a member may reach and the sharing levels that let them.
ROUTES = [
    ("get", "", None, {"previews", "use", "manage"}),
    ("post", "terminal/", {"cols": 80, "rows": 24}, {"use", "manage"}),
    ("patch", "", {"name": "renamed"}, {"manage"}),
    ("post", "stop/", None, {"manage"}),
    ("post", "resume/", None, {"manage"}),
    ("delete", "", None, {"manage"}),
    # Captured images belong to the workspace owner alone.
    ("post", "image-instances/", {"name": "copy"}, set()),
]
DENIED = [
    pytest.param(sharing, method, suffix, payload, id=f"{sharing}-{method}-{suffix}")
    for sharing in WorkspaceSharing
    for method, suffix, payload, allowed in ROUTES
    if sharing not in allowed
]


def _share(workspace: Workspace, sharing: str) -> None:
    workspace.sharing = sharing
    workspace.save(update_fields=["sharing"])


def _send(client: Client, method: str, url: str, payload: object = None) -> Any:
    kwargs = (
        {}
        if payload is None
        else {"data": json.dumps(payload), "content_type": "application/json"}
    )
    return getattr(client, method)(url, **kwargs)


def _url(workspace: Workspace, suffix: str = "") -> str:
    return f"/api/v1/workspaces/{workspace.id}/{suffix}"


@pytest.fixture
def owner_client(owner, organization) -> Client:
    return api_client(owner, organization)


@pytest.fixture
def member_client(colleague, organization) -> Client:
    return api_client(colleague, organization)


@pytest.fixture
def close_room(monkeypatch) -> AsyncMock:
    """Closing the members' room of a workspace on every server process."""
    close = AsyncMock()
    monkeypatch.setattr("common.realtime.close_shared_workspace_room", close)
    return close


# -- Reads ---------------------------------------------------------------------


def test_members_list_shared_workspaces_with_their_access_and_owner(
    workspace, owner, colleague, organization, member_client
):
    owner.first_name, owner.last_name = "Grace", "Hopper"
    owner.save(update_fields=["first_name", "last_name"])
    _share(workspace, WorkspaceSharing.USE)
    workspace.credentials.add(create_env_credential(organization, owner))
    plugin = Plugin.objects.create(name="p", slug=uuid.uuid4().hex, enabled=False)
    WorkspacePluginActivation.objects.create(
        workspace=workspace, plugin=plugin, enabled_by=owner
    )
    own = create_workspace(runner=workspace.runner, created_by=colleague)
    # Private workspaces of others and shared ones of other orgs stay hidden.
    create_workspace(runner=workspace.runner, created_by=owner)
    elsewhere = create_org("elsewhere")
    create_workspace(
        runner=create_runner(elsewhere),
        created_by=create_member(elsewhere),
        sharing=WorkspaceSharing.MANAGE,
    )

    listed = {
        entry["id"]: entry for entry in member_client.get("/api/v1/workspaces/").json()
    }
    detail = member_client.get(_url(workspace)).json()

    assert set(listed) == {str(workspace.id), str(own.id)}
    shared = listed[str(workspace.id)]
    assert shared == detail
    assert (shared["sharing"], shared["access"]) == ("use", "use")
    assert shared["owner_label"] == "Grace Hopper"
    assert (shared["credential_ids"], shared["plugin_ids"]) == ([], [])
    assert listed[str(own.id)]["access"] == "owner"


def test_the_owner_reads_the_sharing_and_their_selections(
    workspace, owner, organization, owner_client
):
    _share(workspace, WorkspaceSharing.PREVIEWS)
    credential = create_env_credential(organization, owner)
    workspace.credentials.add(credential)

    [listed] = owner_client.get("/api/v1/workspaces/").json()

    assert (listed["sharing"], listed["access"]) == ("previews", "owner")
    assert listed["credential_ids"] == [str(credential.id)]


@pytest.mark.parametrize(("sharing", "method", "suffix", "payload"), DENIED)
def test_members_without_the_access_a_route_needs_get_not_found(
    workspace, member_client, emit, sharing, method, suffix, payload
):
    _share(workspace, sharing)
    before = Workspace.objects.values().get(id=workspace.id)

    response = _send(member_client, method, _url(workspace, suffix), payload)

    assert response.status_code == 404, response.content
    assert Workspace.objects.values().get(id=workspace.id) == before
    emit.assert_not_awaited()


# -- Changes -------------------------------------------------------------------


@pytest.mark.parametrize(
    ("previous", "current", "closes"),
    [
        (WorkspaceSharing.PRIVATE, WorkspaceSharing.USE, False),
        (WorkspaceSharing.MANAGE, WorkspaceSharing.PREVIEWS, True),
    ],
)
def test_the_owner_shares_and_announces_the_change(
    workspace,
    owner,
    colleague,
    owner_client,
    frontend,
    close_room,
    django_capture_on_commit_callbacks,
    previous,
    current,
    closes,
):
    _share(workspace, previous)

    with django_capture_on_commit_callbacks(execute=True):
        response = _send(owner_client, "patch", _url(workspace), {"sharing": current})

    assert response.status_code == 200, response.content
    assert response.json()["sharing"] == current
    workspace.refresh_from_db()
    assert workspace.sharing == current
    [announced] = [
        call
        for call in frontend.await_args_list
        if call.args[0] == "workspace:sharing_changed"
    ]
    assert announced.args[1] == {"workspace_id": str(workspace.id), "sharing": current}
    assert set(announced.kwargs["user_ids"]) >= {str(owner.id), str(colleague.id)}
    assert close_room.await_count == (1 if closes else 0)


def test_an_unchanged_sharing_announces_nothing(
    workspace, owner_client, frontend, close_room, django_capture_on_commit_callbacks
):
    _share(workspace, WorkspaceSharing.USE)

    with django_capture_on_commit_callbacks(execute=True):
        response = _send(owner_client, "patch", _url(workspace), {"sharing": "use"})

    assert response.status_code == 200, response.content
    assert not [
        call
        for call in frontend.await_args_list
        if call.args[0] == "workspace:sharing_changed"
    ]
    close_room.assert_not_awaited()


def test_an_unknown_sharing_is_refused(workspace, owner_client):
    response = _send(owner_client, "patch", _url(workspace), {"sharing": "public"})

    assert response.status_code == 422
    workspace.refresh_from_db()
    assert workspace.sharing == WorkspaceSharing.PRIVATE


@pytest.mark.parametrize(
    "change",
    [
        {"sharing": "private"},
        {"credential_ids": []},
        {"plugin_ids": []},
        {"name": "renamed", "sharing": "use"},
    ],
    ids=["sharing", "credentials", "plugins", "mixed"],
)
def test_managers_cannot_change_what_only_the_owner_may(
    workspace, owner, organization, member_client, frontend, change
):
    _share(workspace, WorkspaceSharing.MANAGE)
    credential = create_env_credential(organization, owner)
    workspace.credentials.add(credential)

    response = _send(member_client, "patch", _url(workspace), change)

    assert response.status_code == 403, response.content
    assert response.json()["code"] == "owner_required"
    workspace.refresh_from_db()
    assert (workspace.sharing, workspace.name) == (
        WorkspaceSharing.MANAGE,
        "Fixture Workspace",
    )
    assert list(workspace.credentials.all()) == [credential]
    frontend.assert_not_awaited()


def test_managers_rename_and_stop_a_shared_workspace(
    workspace, member_client, emit, django_capture_on_commit_callbacks
):
    _share(workspace, WorkspaceSharing.MANAGE)

    renamed = _send(member_client, "patch", _url(workspace), {"name": "Team box"})
    with django_capture_on_commit_callbacks(execute=True):
        stopped = _send(member_client, "post", _url(workspace, "stop/"))

    assert renamed.status_code == 200, renamed.content
    assert renamed.json()["name"] == "Team box"
    assert stopped.status_code == 202, stopped.content
    workspace.refresh_from_db()
    assert workspace.name == "Team box"
    assert emit.await_args.args[1] == "task:stop_workspace"


def test_members_who_use_a_workspace_open_their_own_terminal(
    workspace, colleague, member_client, emit
):
    _share(workspace, WorkspaceSharing.USE)

    response = _send(
        member_client, "post", _url(workspace, "terminal/"), {"cols": 80, "rows": 24}
    )

    assert response.status_code == 202, response.content
    event, request = emit.await_args.args[1:3]
    assert (event, request["owner"]) == ("task:start_terminal", str(colleague.pk))


def test_former_members_lose_a_shared_workspace(
    workspace, colleague, organization, member_client
):
    _share(workspace, WorkspaceSharing.MANAGE)
    colleague.memberships.filter(organization=organization).delete()

    assert member_client.get(_url(workspace)).status_code == 404
    assert _send(member_client, "post", _url(workspace, "stop/")).status_code == 404
