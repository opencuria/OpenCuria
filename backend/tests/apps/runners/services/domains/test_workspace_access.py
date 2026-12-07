"""Realtime and unattended workspace access share one membership rule."""

from __future__ import annotations

import uuid

import pytest
from django.contrib.auth import get_user_model

from apps.organizations.models import Membership, MembershipRole
from apps.runners.exceptions import WorkspaceNotFoundError
from apps.runners.services.composition import RunnerService
from apps.runners.services.domains.workspace_access import WorkspaceAccessService
from tests.apps.runners.factories import create_member, create_org, create_user

pytestmark = pytest.mark.django_db


@pytest.fixture
def access() -> WorkspaceAccessService:
    return RunnerService(sio_server=None).workspace_access


def test_only_active_owners_reach_their_workspace_and_desktop(
    access, workspace, organization
):
    workspace_id = str(workspace.id)
    owner = create_member(organization, workspace.created_by)
    admin = create_member(organization, role=MembershipRole.ADMIN)
    member = create_member(organization)

    assert [
        access.can_user_access_workspace(user.id, workspace_id)
        for user in (owner, admin, member, create_user())
    ] == [True, False, False, False]
    # Viewer resolution identifies the member; ownership is checked by the caller.
    assert access.resolve_desktop_viewer(str(admin.id), workspace_id) == (
        admin,
        organization.id,
    )
    for user_id, target in (
        (str(create_user().id), workspace_id),
        (str(owner.id), str(uuid.uuid4())),
        ("not-a-user", workspace_id),
    ):
        with pytest.raises(WorkspaceNotFoundError):
            access.resolve_desktop_viewer(user_id, target)
    # Live sockets and desktop cookies stop working once a user is deactivated.
    get_user_model().objects.filter(pk=owner.pk).update(is_active=False)
    assert not access.can_user_access_workspace(owner.id, workspace_id)
    with pytest.raises(WorkspaceNotFoundError):
        access.resolve_desktop_viewer(str(owner.id), workspace_id)


def test_unattended_work_needs_an_active_member_owning_the_workspace(
    access, workspace, organization
):
    owner = create_member(organization, workspace.created_by)
    admin = create_member(organization, role=MembershipRole.ADMIN)

    def owns(user, organization_id=organization.id, workspace_id=workspace.id):
        return access.is_active_workspace_owner(
            user.id, workspace_id, organization_id=organization_id
        )

    assert owns(owner)
    assert not owns(admin)
    assert not owns(owner, organization_id=create_org().id)
    assert not owns(owner, workspace_id=uuid.uuid4())
    get_user_model().objects.filter(pk=owner.pk).update(is_active=False)
    assert not owns(owner)
    get_user_model().objects.filter(pk=owner.pk).update(is_active=True)
    Membership.objects.filter(user=owner, organization=organization).delete()
    assert not owns(owner)
