"""Workspace REST reads, owner scoping and credential selection on create."""

from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime, timedelta

import pytest
from django.db import connection
from django.test import Client
from django.test.utils import CaptureQueriesContext

from apps.accounts.models import APIKeyPermission
from apps.credentials.models import Credential, CredentialService
from apps.harness.models.sessions import HarnessSession
from apps.organizations.models import Membership
from apps.plugins.models import Plugin, WorkspacePluginActivation
from apps.runners.api import images as images_api
from apps.runners.api import interactive_sessions as interactive_sessions_api
from apps.runners.api import workspaces as workspaces_api
from apps.runners.models.images import ImageDefinition, ImageInstance
from apps.runners.models.workspaces import LifecycleCommand, Task, Workspace
from apps.runners.services.composition import RunnerService
from common.workspace_sharing import WorkspaceAccess
from tests.apps.runners.factories import (
    api_client,
    build_version_fields,
    create_built_image,
    create_env_credential,
    create_image,
    create_org,
    create_runner,
    create_workspace,
    make_line,
)
from tests.support.routes import served_by

pytestmark = pytest.mark.django_db
served = served_by(workspaces_api, images_api, interactive_sessions_api)
OBSERVED_AT = datetime(2026, 10, 28, 12, tzinfo=UTC)
READ = [APIKeyPermission.WORKSPACES_READ]


def _read_both(workspace, client: Client):
    """List and detail expose the same workspace representation."""
    detail = client.get(f"/api/v1/workspaces/{workspace.id}/")
    listing = client.get("/api/v1/workspaces/")
    assert detail.status_code == listing.status_code == 200
    [listed] = listing.json()
    assert listed == detail.json()
    return listed


def _opaque_credentials(user, kinds=("env", "provider_secret", "mcp_oauth")):
    """Stored selections whose values cannot be decrypted."""
    return [
        Credential.objects.create(
            user=user,
            service=CredentialService.objects.create(
                name=kind, slug=uuid.uuid4().hex, credential_type=kind
            ),
            name=kind,
            encrypted_value="opaque-secret-that-must-not-be-returned",
        )
        for kind in kinds
    ]


def _select_plugins(workspace, user, plugins) -> None:
    for plugin in plugins:
        WorkspacePluginActivation.objects.create(
            workspace=workspace, plugin=plugin, enabled_by=user
        )


def test_selection_metadata_is_ordered_and_never_decrypted(workspace, owner):
    """Stored selections are listed newest first; internal accounts stay hidden."""
    credentials = _opaque_credentials(owner)
    workspace.credentials.set(credentials)
    plugins = [
        Plugin.objects.create(name=name, slug=uuid.uuid4().hex, enabled=False)
        for name in ("Z first selected", "A last selected")
    ]
    _select_plugins(workspace, owner, plugins)

    data = _read_both(workspace, api_client(owner, workspace.organization, READ))

    assert data["credential_ids"] == [str(credentials[2].id), str(credentials[0].id)]
    assert data["plugin_ids"] == [str(plugin.id) for plugin in reversed(plugins)]
    assert "opaque-secret" not in str(data)
    assert data["credentials_present"] is False
    assert data["has_active_session"] is False


@pytest.mark.parametrize(
    ("status", "timeout"), [("running", 30), ("stopped", 30), ("running", 0)]
)
def test_auto_stop_disk_usage_and_removal_metadata(
    workspace, owner, organization, status, timeout
):
    """Auto-stop is advertised only for a running workspace with a timeout."""
    organization.workspace_auto_stop_timeout_minutes = timeout
    organization.save(update_fields=["workspace_auto_stop_timeout_minutes"])
    workspace.status = status
    workspace.last_activity_at = OBSERVED_AT
    workspace.disk_used_bytes = 1
    workspace.disk_free_bytes = 2
    workspace.disk_total_bytes = 3
    workspace.disk_usage_observed_at = OBSERVED_AT
    workspace.delete_last_error = "last removal failed"
    workspace.delete_attempt_count = 2
    workspace.save()

    data = _read_both(workspace, api_client(owner, organization, READ))

    expected = OBSERVED_AT + timedelta(minutes=timeout)
    assert data["runner_online"] is True
    assert data["auto_stop_timeout_minutes"] == timeout
    assert data["auto_stop_at"] == (
        expected.isoformat().replace("+00:00", "Z")
        if status == "running" and timeout
        else None
    )
    assert data["disk_usage"] == {
        "used_bytes": 1,
        "free_bytes": 2,
        "total_bytes": 3,
        "observed_at": OBSERVED_AT.isoformat().replace("+00:00", "Z"),
    }
    assert data["delete_last_error"] == "last removal failed"
    assert data["delete_attempt_count"] == 2
    assert "repos" not in data
    assert data["pending_base_image"] is None


def test_base_and_pending_image_versions(workspace, owner, runner, organization):
    """Current/pending versions and update availability keep their meaning."""
    _, (base, latest) = make_line(runner, owner, ("ready", "ready"))
    workspace.base_image_instance = base
    workspace.pending_base_image_instance = latest
    workspace.save()

    data = _read_both(workspace, api_client(owner, organization, READ))

    assert data["base_image_name"] == base.name
    assert data["base_image"]["id"] == str(base.id)
    assert data["base_image"]["latest_id"] == str(latest.id)
    assert data["base_image"]["update_available"] is True
    assert data["pending_base_image"]["id"] == str(latest.id)
    assert data["pending_base_image"]["update_available"] is False


def test_recipe_image_shows_the_recipe_name(workspace, owner, organization):
    definition = ImageDefinition.objects.create(name="Recipe name")
    workspace.base_image_instance = ImageInstance.objects.create(
        **build_version_fields(workspace.runner, definition=definition),
        runner=workspace.runner,
        name="Immutable build name",
        status="ready",
    )
    workspace.save()

    data = _read_both(workspace, api_client(owner, organization, READ))

    assert data["base_image_name"] == "Recipe name"
    assert data["base_image"]["line_kind"] == "definition"


@pytest.mark.parametrize("busy", [False, True])
def test_activity_includes_children_of_idle_root_sessions(
    workspace, owner, organization, busy
):
    root = HarnessSession.objects.create(
        workspace=workspace, organization_id=organization.id, status="idle"
    )
    HarnessSession.objects.create(
        workspace=workspace,
        organization_id=organization.id,
        parent=root,
        status="busy" if busy else "idle",
    )

    data = _read_both(workspace, api_client(owner, organization, READ))

    assert data["has_active_session"] is busy


def _list_cases(runner, user, count: int) -> None:
    """Workspaces on captured and built lines with shared selections."""
    credentials = _opaque_credentials(user, ("env", "mcp_oauth"))
    plugins = [
        Plugin.objects.create(name=name, slug=uuid.uuid4().hex, enabled=False)
        for name in ("first", "second")
    ]
    for index in range(count):
        if index % 2:
            _, (base, pending) = make_line(runner, user, ("ready", "ready"))
        else:
            base = create_built_image(runner, user)
            pending = None
        workspace = create_workspace(
            runner=runner,
            created_by=user,
            status="running",
            base_image_instance=base,
            pending_base_image_instance=pending,
        )
        workspace.credentials.set(credentials)
        _select_plugins(workspace, user, plugins)


def test_list_queries_do_not_grow_with_the_list(runner, owner, organization):
    client = api_client(owner, organization, READ)
    counts = []
    for count in (3, 30):
        _list_cases(runner, owner, count)
        with CaptureQueriesContext(connection) as captured:
            response = client.get("/api/v1/workspaces/")
        assert response.status_code == 200
        counts.append(len(captured))

    assert len(response.json()) == 33
    assert counts[0] == counts[1]


def test_members_and_admins_list_only_their_own_workspaces(
    workspace, owner, admin, organization
):
    admin_workspace = create_workspace(runner=workspace.runner, created_by=admin)

    for user, own in ((owner, workspace), (admin, admin_workspace)):
        listed = api_client(user, organization, READ).get("/api/v1/workspaces/")
        assert [entry["id"] for entry in listed.json()] == [str(own.id)]


def test_runner_filter_stays_inside_the_active_organization(
    workspace, owner, organization
):
    """A runner of another organization lists nothing, even the caller's own."""
    other_runner = create_runner(create_org())
    create_workspace(runner=other_runner, created_by=owner, name="Former")
    client = api_client(owner, organization, READ)

    foreign = client.get(f"/api/v1/workspaces/?runner_id={other_runner.id}")
    own = client.get(f"/api/v1/workspaces/?runner_id={workspace.runner_id}")

    assert foreign.status_code == 200
    assert foreign.json() == []
    assert [entry["id"] for entry in own.json()] == [str(workspace.id)]


def test_former_member_loses_access_to_own_workspaces(workspace, owner, organization):
    """Owning a workspace is not enough once the membership is gone."""
    from apps.runners.exceptions import WorkspaceNotFoundError

    access = RunnerService(sio_server=None).workspace_access

    def lookup() -> object:
        return access.get_workspace_for_user(
            workspace.id,
            user=owner,
            organization_id=organization.id,
            access=WorkspaceAccess.OWNER,
        )

    assert lookup() == workspace
    client = api_client(owner, organization, READ)

    Membership.objects.filter(user=owner, organization=organization).delete()

    with pytest.raises(WorkspaceNotFoundError):
        lookup()
    assert client.get(f"/api/v1/workspaces/{workspace.id}/").status_code == 404


def test_missing_permission_is_forbidden(workspace, owner, organization):
    client = api_client(owner, organization, [])

    assert client.get(f"/api/v1/workspaces/{workspace.id}/").status_code == 403


@pytest.mark.parametrize("actor", ["admin", "colleague"])
@pytest.mark.parametrize(
    ("method", "suffix", "payload", "permission"),
    [
        ("get", "", None, APIKeyPermission.WORKSPACES_READ),
        (
            "post",
            "terminal/",
            {"cols": 80, "rows": 24},
            APIKeyPermission.TERMINAL_ACCESS,
        ),
        ("patch", "", {"name": "renamed"}, APIKeyPermission.WORKSPACES_UPDATE),
        ("post", "stop/", None, APIKeyPermission.WORKSPACES_STOP),
        ("post", "resume/", None, APIKeyPermission.WORKSPACES_RESUME),
        ("delete", "", None, APIKeyPermission.WORKSPACES_DELETE),
        ("post", "image-instances/", {"name": "copy"}, APIKeyPermission.IMAGES_CREATE),
    ],
)
def test_other_users_workspaces_are_not_found(
    request, workspace, owner, organization, actor, method, suffix, payload, permission
):
    """Private workspaces stay with their owner, also for organization admins."""
    client = api_client(request.getfixturevalue(actor), organization, [permission])
    kwargs = (
        {}
        if payload is None
        else {"data": json.dumps(payload), "content_type": "application/json"}
    )

    response = getattr(client, method)(
        f"/api/v1/workspaces/{workspace.id}/{suffix}", **kwargs
    )

    assert response.status_code == 404


CREATE = [APIKeyPermission.WORKSPACES_CREATE, APIKeyPermission.CREDENTIALS_READ]


def _create(client: Client, image, credential):
    return client.post(
        "/api/v1/workspaces/",
        data=json.dumps(
            {
                "name": "With credentials",
                "image_instance_id": str(image.id),
                "credential_ids": [str(credential.id)],
            }
        ),
        content_type="application/json",
    )


@pytest.mark.django_db(transaction=True)
def test_create_attaches_selected_credentials_and_dispatches_secrets(
    runner, owner, organization, emit
):
    credential = create_env_credential(
        organization, owner, env_var="SELECTED_TOKEN", value="rest-selected-secret"
    )

    response = _create(
        api_client(owner, organization, CREATE), create_image(runner, owner), credential
    )

    assert response.status_code == 202, response.content
    assert "rest-selected-secret" not in response.content.decode()
    workspace = Workspace.objects.get(pk=response.json()["workspace_id"])
    assert list(workspace.credentials.values_list("id", flat=True)) == [credential.id]
    payload = next(arg for arg in emit.await_args.args if isinstance(arg, dict))
    assert payload["env_vars"] == {"SELECTED_TOKEN": "rest-selected-secret"}


@pytest.mark.django_db(transaction=True)
def test_create_clones_no_repositories_even_when_an_older_client_names_them(
    runner, owner, organization, emit
):
    """Users clone themselves; a blank name falls back to the workspace id."""
    response = api_client(owner, organization, CREATE).post(
        "/api/v1/workspaces/",
        data=json.dumps(
            {
                "name": "  ",
                "image_instance_id": str(create_image(runner, owner).id),
                "repos": ["https://github.com/acme/api.git"],
            }
        ),
        content_type="application/json",
    )

    assert response.status_code == 202, response.content
    workspace = Workspace.objects.get(pk=response.json()["workspace_id"])
    assert workspace.name == f"workspace-{str(workspace.id)[:8]}"
    payload = next(arg for arg in emit.await_args.args if isinstance(arg, dict))
    assert "repos" not in payload
    stored = LifecycleCommand.objects.get(task_id=response.json()["task_id"])
    assert "repos" not in stored.payload


@pytest.mark.django_db(transaction=True)
def test_create_rejects_another_users_credential_without_side_effects(
    runner, owner, colleague, organization, emit
):
    from apps.credentials.services.credentials import CredentialSvc

    service_credential = create_env_credential(organization, colleague)
    foreign = CredentialSvc().create_personal_credential(
        service_id=service_credential.service_id,
        name="Colleague credential",
        value="secret",
        user=colleague,
        org_id=organization.id,
    )
    image = create_image(runner, owner)
    before = (Workspace.objects.count(), Task.objects.count())

    response = _create(api_client(owner, organization, CREATE), image, foreign)

    assert response.status_code == 404, response.content
    assert response.json()["code"] == "not_found"
    assert (Workspace.objects.count(), Task.objects.count()) == before
    emit.assert_not_awaited()
