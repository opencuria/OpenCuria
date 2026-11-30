from __future__ import annotations

import json
import uuid

import pytest
from django.contrib.auth import get_user_model
from django.test import Client

from apps.accounts.models import APIKey, APIKeyPermission
from apps.organizations.models import Membership, MembershipRole, Organization
from apps.runners.enums import RunnerStatus, WorkspaceStatus
from apps.runners.models.runners import Runner
from apps.runners.tests.factories import create_workspace
from apps.runners.tests.test_image_versions import make_line
from common.utils import generate_api_token, hash_token


def _make_client(*, user, org, permissions: list[str]) -> Client:
    token = generate_api_token()
    APIKey.objects.create(
        user=user,
        name=f"ws-access-{uuid.uuid4().hex[:6]}",
        key_hash=hash_token(token),
        key_prefix=token[:12],
        permissions=permissions,
    )
    return Client(
        HTTP_X_API_KEY=token,
        HTTP_X_ORGANIZATION_ID=str(org.id),
    )


@pytest.fixture
def workspace_access_setup(db):
    user_model = get_user_model()
    org = Organization.objects.create(
        name=f"Workspace Access Org {uuid.uuid4().hex[:6]}",
        slug=f"workspace-access-org-{uuid.uuid4().hex[:8]}",
    )
    owner = user_model.objects.create_user(
        email=f"owner-{uuid.uuid4().hex[:6]}@example.com",
        password="secret",
    )
    foreign_admin = user_model.objects.create_user(
        email=f"foreign-admin-{uuid.uuid4().hex[:6]}@example.com",
        password="secret",
    )
    foreign_member = user_model.objects.create_user(
        email=f"foreign-member-{uuid.uuid4().hex[:6]}@example.com",
        password="secret",
    )
    Membership.objects.create(user=owner, organization=org, role=MembershipRole.MEMBER)
    Membership.objects.create(
        user=foreign_admin,
        organization=org,
        role=MembershipRole.ADMIN,
    )
    Membership.objects.create(
        user=foreign_member,
        organization=org,
        role=MembershipRole.MEMBER,
    )

    runner = Runner.objects.create(
        name="workspace-access-runner",
        api_token_hash=hash_token("workspace-access-runner-token"),
        status=RunnerStatus.ONLINE,
        sid="workspace-access-runner-sid",
        organization=org,
    )
    owner_workspace = create_workspace(
        runner=runner,
        name="Owner Workspace",
        status=WorkspaceStatus.RUNNING,
        created_by=owner,
    )
    admin_workspace = create_workspace(
        runner=runner,
        name="Admin Workspace",
        status=WorkspaceStatus.RUNNING,
        created_by=foreign_admin,
    )
    line, _ = make_line(runner, owner)
    return {
        "org": org,
        "owner": owner,
        "foreign_admin": foreign_admin,
        "foreign_member": foreign_member,
        "owner_workspace": owner_workspace,
        "admin_workspace": admin_workspace,
        "image": line,
    }


@pytest.mark.django_db
def test_runner_filter_stays_inside_the_active_organization(workspace_access_setup):
    """A runner of another organization lists nothing, even the caller's own."""
    owner = workspace_access_setup["owner"]
    other_org = Organization.objects.create(
        name="Former Org", slug=f"former-org-{uuid.uuid4().hex[:8]}"
    )
    other_runner = Runner.objects.create(
        name="former-runner",
        api_token_hash=hash_token("former-runner-token"),
        organization=other_org,
    )
    create_workspace(runner=other_runner, created_by=owner, name="Former")
    client = _make_client(
        user=owner,
        org=workspace_access_setup["org"],
        permissions=[APIKeyPermission.WORKSPACES_READ.value],
    )

    foreign = client.get(f"/api/v1/workspaces/?runner_id={other_runner.id}")
    own = client.get(
        "/api/v1/workspaces/"
        f"?runner_id={workspace_access_setup['owner_workspace'].runner_id}"
    )

    assert foreign.status_code == 200
    assert foreign.json() == []
    assert [entry["id"] for entry in own.json()] == [
        str(workspace_access_setup["owner_workspace"].id)
    ]


@pytest.mark.django_db
def test_former_member_loses_access_to_own_workspaces(workspace_access_setup):
    """Owning a workspace is not enough once the membership is gone."""
    from apps.runners.exceptions import WorkspaceNotFoundError
    from apps.runners.services import RunnerService

    owner = workspace_access_setup["owner"]
    org = workspace_access_setup["org"]
    workspace = workspace_access_setup["owner_workspace"]
    access = RunnerService(sio_server=None).workspace_access
    assert access.get_workspace_for_user(
        workspace.id, user=owner, organization_id=org.id
    ) == workspace

    Membership.objects.filter(user=owner, organization=org).delete()

    with pytest.raises(WorkspaceNotFoundError):
        access.get_workspace_for_user(workspace.id, user=owner, organization_id=org.id)
    client = _make_client(
        user=owner, org=org, permissions=[APIKeyPermission.WORKSPACES_READ.value]
    )
    assert client.get(f"/api/v1/workspaces/{workspace.id}/").status_code == 404


@pytest.mark.django_db
def test_admin_only_sees_own_workspaces(workspace_access_setup):
    client = _make_client(
        user=workspace_access_setup["foreign_admin"],
        org=workspace_access_setup["org"],
        permissions=[APIKeyPermission.WORKSPACES_READ.value],
    )

    response = client.get("/api/v1/workspaces/")

    assert response.status_code == 200
    assert [entry["id"] for entry in response.json()] == [
        str(workspace_access_setup["admin_workspace"].id)
    ]


def test_workspace_image_artifact_api_only_exposes_capture():
    from config.urls import api

    assert {
        path: set(operations)
        for path, operations in api.get_openapi_schema()["paths"].items()
        if path.startswith("/api/v1/workspaces/") and "/image-artifacts/" in path
    } == {"/api/v1/workspaces/{workspace_id}/image-artifacts/": {"post"}}


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("actor_key", "can_clone", "expected_status"),
    [
        ("owner", True, 202),
        ("owner", False, 403),
        ("foreign_admin", True, 404),
        ("foreign_member", True, 404),
    ],
)
def test_captured_image_clone_access(
    workspace_access_setup, monkeypatch, actor_key, can_clone, expected_status
):
    from apps.runners.services import get_runner_service

    async def fake_emit(*args, **kwargs):
        return None

    monkeypatch.setattr(get_runner_service().runner_transport, "emit_to_runner", fake_emit)

    client = _make_client(
        user=workspace_access_setup[actor_key],
        org=workspace_access_setup["org"],
        permissions=[APIKeyPermission.IMAGES_CLONE.value] if can_clone else [],
    )
    image = workspace_access_setup["image"]
    response = client.post(
        f"/api/v1/captured-images/{image.id}/workspaces/",
        data=json.dumps({"name": "owner-clone"}),
        content_type="application/json",
    )

    assert response.status_code == expected_status, response.content[:500]
    if expected_status == 202:
        body = response.json()
        assert "workspace_id" in body
        assert "task_id" in body
        assert body["plugin_ids"] == []


@pytest.mark.django_db
@pytest.mark.parametrize("actor_key", ["foreign_admin", "foreign_member"])
@pytest.mark.parametrize(
    ("method", "path_template", "payload", "permissions"),
    [
        (
            "get",
            "/api/v1/workspaces/{workspace_id}/",
            None,
            [APIKeyPermission.WORKSPACES_READ.value],
        ),
        (
            "post",
            "/api/v1/workspaces/{workspace_id}/terminal/",
            {"cols": 80, "rows": 24},
            [APIKeyPermission.TERMINAL_ACCESS.value],
        ),
        (
            "patch",
            "/api/v1/workspaces/{workspace_id}/",
            {"name": "renamed"},
            [APIKeyPermission.WORKSPACES_UPDATE.value],
        ),
        (
            "post",
            "/api/v1/workspaces/{workspace_id}/stop/",
            None,
            [APIKeyPermission.WORKSPACES_STOP.value],
        ),
        (
            "post",
            "/api/v1/workspaces/{workspace_id}/resume/",
            None,
            [APIKeyPermission.WORKSPACES_RESUME.value],
        ),
        (
            "delete",
            "/api/v1/workspaces/{workspace_id}/",
            None,
            [APIKeyPermission.WORKSPACES_DELETE.value],
        ),
        (
            "post",
            "/api/v1/workspaces/{workspace_id}/image-artifacts/",
            {"name": "snapshot"},
            [APIKeyPermission.IMAGES_CREATE.value],
        ),
    ],
)
def test_foreign_workspace_endpoints_return_not_found(
    workspace_access_setup,
    actor_key: str,
    method: str,
    path_template: str,
    payload: dict | None,
    permissions: list[str],
):
    client = _make_client(
        user=workspace_access_setup[actor_key],
        org=workspace_access_setup["org"],
        permissions=permissions,
    )
    path = path_template.format(
        workspace_id=workspace_access_setup["owner_workspace"].id,
    )

    request = getattr(client, method)
    if payload is None:
        response = request(path)
    else:
        response = request(
            path,
            data=json.dumps(payload),
            content_type="application/json",
        )

    assert response.status_code == 404


@pytest.mark.django_db
def test_take_desktop_control_requires_harness_run(workspace_access_setup):
    """A terminal-only API key cannot abort computer-use via take-control."""
    client = _make_client(
        user=workspace_access_setup["owner"],
        org=workspace_access_setup["org"],
        permissions=[APIKeyPermission.TERMINAL_ACCESS.value],
    )
    response = client.post(
        f"/api/v1/workspaces/{workspace_access_setup['owner_workspace'].id}"
        "/desktop/take-control/"
    )
    assert response.status_code == 403
    assert response.json()["code"] == "permission_denied"


@pytest.mark.django_db
def test_take_desktop_control_aborts_computeruse(workspace_access_setup, monkeypatch):
    """Take-control with terminal + harness:run aborts busy computer-use sessions."""
    from apps.runners.services.infra.harness_gateway import get_harness_gateway

    aborted_id = uuid.uuid4()
    calls = []

    async def fake_abort(workspace_id):
        calls.append(workspace_id)
        return [aborted_id]

    monkeypatch.setattr(get_harness_gateway(), "abort_busy_computeruse", fake_abort)
    client = _make_client(
        user=workspace_access_setup["owner"],
        org=workspace_access_setup["org"],
        permissions=[
            APIKeyPermission.TERMINAL_ACCESS.value,
            APIKeyPermission.HARNESS_RUN.value,
        ],
    )
    response = client.post(
        f"/api/v1/workspaces/{workspace_access_setup['owner_workspace'].id}"
        "/desktop/take-control/"
    )
    assert response.status_code == 200, response.content[:500]
    assert response.json() == {"aborted_session_ids": [str(aborted_id)]}
    assert calls == [workspace_access_setup["owner_workspace"].id]


@pytest.mark.django_db
def test_realtime_access_rules_share_one_membership_lookup(workspace_access_setup):
    """Only owners reach their workspace and its desktop; admins do not."""
    from apps.runners.exceptions import WorkspaceNotFoundError
    from apps.runners.services import RunnerService

    service = RunnerService(sio_server=None)
    workspace_id = str(workspace_access_setup["owner_workspace"].id)
    owner = workspace_access_setup["owner"]
    admin = workspace_access_setup["foreign_admin"]
    member = workspace_access_setup["foreign_member"]
    outsider = get_user_model().objects.create_user(
        email=f"outsider-{uuid.uuid4().hex[:6]}@example.com", password="secret"
    )

    assert [
        service.workspace_access.can_user_access_workspace(user.id, workspace_id)
        for user in (owner, admin, member, outsider)
    ] == [True, False, False, False]
    assert service.workspace_access.resolve_desktop_viewer(
        str(admin.id), workspace_id
    ) == (
        admin,
        workspace_access_setup["org"].id,
    )
    for user_id, target in (
        (str(outsider.id), workspace_id),
        (str(owner.id), str(uuid.uuid4())),
        ("not-a-user", workspace_id),
    ):
        with pytest.raises(WorkspaceNotFoundError):
            service.workspace_access.resolve_desktop_viewer(user_id, target)

    # Live sockets and desktop cookies stop working once a user is deactivated.
    get_user_model().objects.filter(pk__in=[owner.pk, admin.pk]).update(
        is_active=False
    )
    assert not service.workspace_access.can_user_access_workspace(
        owner.id, workspace_id
    )
    with pytest.raises(WorkspaceNotFoundError):
        service.workspace_access.resolve_desktop_viewer(str(owner.id), workspace_id)


@pytest.mark.django_db
def test_active_workspace_owner_requires_creator_org_and_active_membership(
    workspace_access_setup,
):
    """Unattended work acts only while an active org member owns the workspace."""
    from apps.runners.services import RunnerService

    service = RunnerService(sio_server=None)
    org = workspace_access_setup["org"]
    owner = workspace_access_setup["owner"]
    workspace_id = workspace_access_setup["owner_workspace"].id
    other_org = Organization.objects.create(
        name="Other", slug=f"other-{uuid.uuid4().hex[:8]}"
    )

    def owns(user, *, organization=org, workspace=workspace_id):
        return service.workspace_access.is_active_workspace_owner(
            user.id, workspace, organization_id=organization.id
        )

    assert owns(owner)
    assert not owns(workspace_access_setup["foreign_admin"])
    assert not owns(owner, organization=other_org)
    assert not owns(owner, workspace=uuid.uuid4())

    get_user_model().objects.filter(pk=owner.pk).update(is_active=False)
    assert not owns(owner)
    get_user_model().objects.filter(pk=owner.pk).update(is_active=True)
    Membership.objects.filter(user=owner, organization=org).delete()
    assert not owns(owner)


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("actor_key", "status"),
    [("owner", 200), ("foreign_admin", 404), ("foreign_member", 404)],
)
def test_desktop_ticket_follows_desktop_access(
    workspace_access_setup, actor_key: str, status: int
):
    """Only the owner gets a ticket, bound to them and the workspace."""
    from apps.runners.desktop_tickets import redeem_desktop_ticket

    actor = workspace_access_setup[actor_key]
    workspace_id = str(workspace_access_setup["owner_workspace"].id)
    client = _make_client(
        user=actor,
        org=workspace_access_setup["org"],
        permissions=[APIKeyPermission.TERMINAL_ACCESS.value],
    )

    response = client.post(f"/api/v1/workspaces/{workspace_id}/desktop/ticket/")

    assert response.status_code == status
    if status == 200:
        body = response.json()
        assert body["expires_in"] == 60
        other_workspace = str(workspace_access_setup["admin_workspace"].id)
        assert redeem_desktop_ticket(body["ticket"], other_workspace) is None
        assert redeem_desktop_ticket(body["ticket"], workspace_id) == actor.id


@pytest.mark.django_db
def test_desktop_ticket_requires_terminal_access(workspace_access_setup):
    client = _make_client(
        user=workspace_access_setup["owner"],
        org=workspace_access_setup["org"],
        permissions=[APIKeyPermission.WORKSPACES_READ.value],
    )
    response = client.post(
        f"/api/v1/workspaces/{workspace_access_setup['owner_workspace'].id}"
        "/desktop/ticket/"
    )
    assert response.status_code == 403
