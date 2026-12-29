"""Realtime, REST and unattended workspace access share one sharing rule."""

from __future__ import annotations

import uuid

import pytest
from django.contrib.auth import get_user_model

from apps.organizations.models import Membership, MembershipRole
from apps.runners.exceptions import WorkspaceNotFoundError
from apps.runners.services.composition import RunnerService
from apps.runners.services.domains.workspace_access import (
    WorkspaceAccessService,
    workspace_access_of,
    workspace_allows,
)
from common.workspace_sharing import WorkspaceAccess, WorkspaceSharing
from tests.apps.runners.factories import (
    create_member,
    create_org,
    create_runner,
    create_user,
    create_workspace,
)

pytestmark = pytest.mark.django_db

#: Per sharing level, the access every other active member gets.
MEMBER_ACCESS = {
    WorkspaceSharing.PRIVATE: None,
    WorkspaceSharing.PREVIEWS: WorkspaceAccess.PREVIEWS,
    WorkspaceSharing.USE: WorkspaceAccess.USE,
    WorkspaceSharing.MANAGE: WorkspaceAccess.MANAGE,
}
#: Every (sharing, required access) pair with whether a member is granted it.
MATRIX = [
    (sharing, required, granted is not None and granted.allows(required))
    for sharing, granted in MEMBER_ACCESS.items()
    for required in WorkspaceAccess
]


@pytest.fixture
def access() -> WorkspaceAccessService:
    return RunnerService(sio_server=None).workspace_access


@pytest.fixture
def owner(workspace, organization):
    return create_member(organization, workspace.created_by)


@pytest.fixture
def member(organization):
    return create_member(organization)


def _share(workspace, sharing: str) -> None:
    workspace.sharing = sharing
    workspace.save(update_fields=["sharing"])


def _deactivate(user) -> None:
    get_user_model().objects.filter(pk=user.pk).update(is_active=False)


def test_new_workspaces_are_private(workspace):
    workspace.refresh_from_db()
    assert workspace.sharing == WorkspaceSharing.PRIVATE


def test_only_active_owners_reach_a_private_workspace_and_desktop(
    access, workspace, organization, owner
):
    workspace_id = str(workspace.id)
    admin = create_member(organization, role=MembershipRole.ADMIN)
    member = create_member(organization)

    assert [
        access.can_user_access_workspace(
            user.id, workspace_id, access=WorkspaceAccess.PREVIEWS
        )
        for user in (owner, admin, member, create_user())
    ] == [True, False, False, False]
    assert access.resolve_desktop_viewer(str(owner.id), workspace_id) == (
        owner,
        organization.id,
    )
    for user_id, target in (
        # Admins do not see their members' private workspaces.
        (str(admin.id), workspace_id),
        (str(create_user().id), workspace_id),
        (str(owner.id), str(uuid.uuid4())),
        ("not-a-user", workspace_id),
    ):
        with pytest.raises(WorkspaceNotFoundError):
            access.resolve_desktop_viewer(user_id, target)
    # Live sockets and desktop cookies stop working once a user is deactivated.
    _deactivate(owner)
    assert not access.can_user_access_workspace(
        owner.id, workspace_id, access=WorkspaceAccess.PREVIEWS
    )
    assert access.user_access(owner.id, workspace_id) is None
    with pytest.raises(WorkspaceNotFoundError):
        access.resolve_desktop_viewer(str(owner.id), workspace_id)


@pytest.mark.parametrize("sharing", list(WorkspaceSharing))
def test_the_owner_has_every_access_at_every_sharing(
    access, workspace, organization, owner, sharing
):
    _share(workspace, sharing)
    assert access.user_access(owner.id, str(workspace.id)) == WorkspaceAccess.OWNER
    for required in WorkspaceAccess:
        found = access.get_workspace_for_user(
            workspace.id, user=owner, organization_id=organization.id, access=required
        )
        assert found.id == workspace.id
        assert access.has_active_access(
            owner.id, workspace.id, organization_id=organization.id, access=required
        )


@pytest.mark.parametrize("sharing", list(WorkspaceSharing))
def test_members_get_the_access_their_sharing_names(access, workspace, member, sharing):
    _share(workspace, sharing)
    assert access.user_access(member.id, str(workspace.id)) == MEMBER_ACCESS[sharing]
    assert workspace_access_of(workspace, member.id) == MEMBER_ACCESS[sharing]


@pytest.mark.parametrize(("sharing", "required", "granted"), MATRIX)
def test_members_reach_a_workspace_only_up_to_its_sharing(
    access, workspace, organization, member, sharing, required, granted
):
    _share(workspace, sharing)
    workspace_id = str(workspace.id)

    assert workspace_allows(workspace, member.id, required) is granted
    assert (
        access.can_user_access_workspace(member.id, workspace_id, access=required)
        is granted
    )
    assert (
        access.has_active_access(
            member.id, workspace.id, organization_id=organization.id, access=required
        )
        is granted
    )
    assert (
        workspace.id
        in access.reachable_workspace_ids(
            member.id, organization_id=organization.id, access=required
        )
    ) is granted
    if granted:
        found = access.get_workspace_for_user(
            workspace.id, user=member, organization_id=organization.id, access=required
        )
        assert found.id == workspace.id
    else:
        with pytest.raises(WorkspaceNotFoundError):
            access.get_workspace_for_user(
                workspace.id,
                user=member,
                organization_id=organization.id,
                access=required,
            )


@pytest.mark.parametrize("sharing", list(WorkspaceSharing))
def test_outsiders_never_reach_a_shared_workspace(
    access, workspace, organization, sharing
):
    _share(workspace, sharing)
    outsider = create_member(create_org("elsewhere"))
    assert access.user_access(outsider.id, str(workspace.id)) is None
    assert not access.has_active_access(
        outsider.id,
        workspace.id,
        organization_id=organization.id,
        access=WorkspaceAccess.PREVIEWS,
    )
    with pytest.raises(WorkspaceNotFoundError):
        access.get_workspace_for_user(
            workspace.id,
            user=outsider,
            organization_id=organization.id,
            access=WorkspaceAccess.PREVIEWS,
        )


def test_a_shared_workspace_of_another_organization_reads_as_missing(
    access, organization, member
):
    elsewhere = create_workspace(
        runner=create_runner(create_org("elsewhere")),
        created_by=create_user(),
        sharing=WorkspaceSharing.MANAGE,
    )
    with pytest.raises(WorkspaceNotFoundError):
        access.get_workspace_for_user(
            elsewhere.id,
            user=member,
            organization_id=organization.id,
            access=WorkspaceAccess.PREVIEWS,
        )
    assert not access.has_active_access(
        member.id,
        elsewhere.id,
        organization_id=organization.id,
        access=WorkspaceAccess.PREVIEWS,
    )
    assert not access.reachable_workspace_ids(
        member.id, organization_id=organization.id, access=WorkspaceAccess.PREVIEWS
    )


def test_inactive_members_lose_a_shared_workspace_at_once(
    access, workspace, organization, member
):
    _share(workspace, WorkspaceSharing.MANAGE)
    workspace_id = str(workspace.id)
    assert access.user_access(member.id, workspace_id) == WorkspaceAccess.MANAGE

    _deactivate(member)

    assert access.user_access(member.id, workspace_id) is None
    assert not access.can_user_access_workspace(
        member.id, workspace_id, access=WorkspaceAccess.PREVIEWS
    )
    assert not access.has_active_access(
        member.id,
        workspace.id,
        organization_id=organization.id,
        access=WorkspaceAccess.PREVIEWS,
    )
    with pytest.raises(WorkspaceNotFoundError):
        access.resolve_desktop_viewer(str(member.id), workspace_id)


def test_former_members_lose_a_shared_workspace_at_once(
    access, workspace, organization, member
):
    _share(workspace, WorkspaceSharing.USE)
    Membership.objects.filter(user=member, organization=organization).delete()
    assert access.user_access(member.id, str(workspace.id)) is None
    assert not access.has_active_access(
        member.id,
        workspace.id,
        organization_id=organization.id,
        access=WorkspaceAccess.PREVIEWS,
    )


@pytest.mark.parametrize(
    ("sharing", "resolves"),
    [
        (WorkspaceSharing.PRIVATE, False),
        (WorkspaceSharing.PREVIEWS, False),
        (WorkspaceSharing.USE, True),
        (WorkspaceSharing.MANAGE, True),
    ],
)
def test_members_view_the_desktop_only_while_they_may_use_it(
    access, workspace, organization, member, sharing, resolves
):
    _share(workspace, sharing)
    if resolves:
        assert access.resolve_desktop_viewer(str(member.id), str(workspace.id)) == (
            member,
            organization.id,
        )
    else:
        with pytest.raises(WorkspaceNotFoundError):
            access.resolve_desktop_viewer(str(member.id), str(workspace.id))


def test_unattended_work_needs_an_active_member_with_access(
    access, workspace, organization, owner
):
    admin = create_member(organization, role=MembershipRole.ADMIN)

    def allowed(
        user,
        organization_id=organization.id,
        workspace_id=workspace.id,
        required=WorkspaceAccess.OWNER,
    ):
        return access.has_active_access(
            user.id, workspace_id, organization_id=organization_id, access=required
        )

    assert allowed(owner)
    assert not allowed(admin, required=WorkspaceAccess.PREVIEWS)
    assert not allowed(owner, organization_id=create_org().id)
    assert not allowed(owner, workspace_id=uuid.uuid4())
    _deactivate(owner)
    assert not allowed(owner)
    get_user_model().objects.filter(pk=owner.pk).update(is_active=True)
    Membership.objects.filter(user=owner, organization=organization).delete()
    assert not allowed(owner)


def test_revoking_a_share_ends_unattended_access(
    access, workspace, organization, member
):
    _share(workspace, WorkspaceSharing.USE)

    def may_use() -> bool:
        return access.has_active_access(
            member.id,
            workspace.id,
            organization_id=organization.id,
            access=WorkspaceAccess.USE,
        )

    assert may_use()
    _share(workspace, WorkspaceSharing.PREVIEWS)
    assert not may_use()


def test_malformed_workspace_ids_grant_nothing(access, owner):
    assert access.user_access(owner.id, "not-a-uuid") is None
    assert not access.can_user_access_workspace(
        owner.id, "not-a-uuid", access=WorkspaceAccess.PREVIEWS
    )


def test_workspaces_on_instance_runners_stay_in_their_organization(
    access, organization
):
    instance_runner = create_runner(instance=True)
    owner = create_member(organization)
    workspace = create_workspace(
        runner=instance_runner,
        organization=organization,
        created_by=owner,
        sharing=WorkspaceSharing.MANAGE,
    )
    colleague = create_member(organization)
    other = create_org()
    outsider = create_member(other, role=MembershipRole.ADMIN)

    assert (
        access.get_workspace_for_user(
            workspace.id,
            user=colleague,
            organization_id=organization.id,
            access=WorkspaceAccess.MANAGE,
        )
        == workspace
    )
    assert access.user_access(outsider.id, str(workspace.id)) is None
    with pytest.raises(WorkspaceNotFoundError):
        access.get_workspace_for_user(
            workspace.id,
            user=outsider,
            organization_id=other.id,
            access=WorkspaceAccess.PREVIEWS,
        )
