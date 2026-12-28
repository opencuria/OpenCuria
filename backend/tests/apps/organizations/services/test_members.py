"""Admins list members, change roles, remove members and hand out reset links."""

from __future__ import annotations

import uuid

import pytest
from django.utils import timezone
from pytest_django.fixtures import Settings

from apps.accounts.models import User
from apps.accounts.services.password_reset import PasswordResetService
from apps.organizations.models import Membership, MembershipRole, Organization
from apps.organizations.services.invitations import InvitationService
from apps.organizations.services.members import MemberService
from common.exceptions import (
    AuthenticationError,
    ConflictError,
    InvalidRequestError,
    LinkInvalidError,
    NotFoundError,
)
from tests.apps.accounts.factories import create_user
from tests.apps.organizations.factories import add_member, create_organization

pytestmark = pytest.mark.django_db


@pytest.fixture
def org() -> Organization:
    return create_organization()


@pytest.fixture
def admin(org: Organization) -> User:
    return add_member(org, "admin@example.com", MembershipRole.ADMIN, first_name="Ada")


@pytest.fixture
def member(org: Organization) -> User:
    return add_member(org, "member@example.com", first_name="Bob")


def role_of(user: User, org: Organization) -> str | None:
    membership = Membership.objects.filter(user=user, organization=org).first()
    return None if membership is None else membership.role


def test_admins_list_every_member_by_name(
    org: Organization, admin: User, member: User
) -> None:
    disabled = add_member(org, "zed@example.com", first_name="Zed", is_active=False)
    add_member(create_organization("Other"), "outsider@example.com")

    listed = MemberService().list_members(admin, org.id)

    assert [m.user for m in listed] == [admin, member, disabled]


def test_members_cannot_list_or_change_members(
    org: Organization, admin: User, member: User
) -> None:
    service = MemberService()

    with pytest.raises(AuthenticationError):
        service.list_members(member, org.id)
    with pytest.raises(AuthenticationError):
        service.change_role(member, org.id, admin.id, "member")
    with pytest.raises(AuthenticationError):
        service.remove(member, org.id, admin.id)
    with pytest.raises(NotFoundError):
        service.list_members(create_user(email="stranger@example.com"), org.id)
    assert role_of(admin, org) == "admin"


def test_admins_promote_and_demote_other_members(
    org: Organization, admin: User, member: User
) -> None:
    promoted = MemberService().change_role(admin, org.id, member.id, "admin")
    assert (promoted.role, role_of(member, org)) == ("admin", "admin")

    MemberService().change_role(member, org.id, admin.id, "member")
    assert role_of(admin, org) == "member"


def test_nobody_changes_or_removes_their_own_membership(
    org: Organization, admin: User
) -> None:
    for change in (
        lambda: MemberService().change_role(admin, org.id, admin.id, "member"),
        lambda: MemberService().remove(admin, org.id, admin.id),
        lambda: MemberService().password_reset_link(admin, org.id, admin.id),
    ):
        with pytest.raises(ConflictError) as raised:
            change()
        assert raised.value.code == "own_membership"
    assert role_of(admin, org) == "admin"


def test_unknown_roles_members_and_organizations_are_refused(
    org: Organization, admin: User, member: User
) -> None:
    with pytest.raises(InvalidRequestError, match="admin or member"):
        MemberService().change_role(admin, org.id, member.id, "owner")
    outsider = add_member(create_organization("Other"), "outsider@example.com")
    with pytest.raises(NotFoundError, match="Member"):
        MemberService().remove(admin, org.id, outsider.id)
    with pytest.raises(NotFoundError, match="Organization"):
        MemberService().remove(admin, uuid.uuid4(), member.id)


def test_removed_members_lose_the_organization_but_keep_their_account(
    org: Organization, admin: User, member: User
) -> None:
    MemberService().remove(admin, org.id, member.id)

    assert role_of(member, org) is None
    assert User.objects.filter(id=member.id, is_active=True).exists()


def test_reset_links_work_for_members_whose_organizations_the_admin_runs(
    settings: Settings, org: Organization, admin: User, member: User
) -> None:
    settings.PUBLIC_URL = "https://opencuria.test"
    second = create_organization("Second")
    Membership.objects.create(user=admin, organization=second, role="admin")
    Membership.objects.create(user=member, organization=second, role="member")

    link = MemberService().password_reset_link(admin, org.id, member.id)

    token = link.url.removeprefix("https://opencuria.test/reset-password/")
    assert PasswordResetService().user_of(token) == member


@pytest.mark.parametrize(
    "change",
    [
        lambda org, admin, member: Membership.objects.filter(user=admin).delete(),
        lambda org, admin, member: Membership.objects.filter(user=admin).update(
            role="member"
        ),
        lambda org, admin, member: User.objects.filter(id=admin.id).update(
            is_active=False
        ),
        lambda org, admin, member: Membership.objects.filter(user=member).delete(),
        lambda org, admin, member: Membership.objects.create(
            user=member, organization=create_organization("Foreign"), role="member"
        ),
        lambda org, admin, member: User.objects.filter(id=member.id).update(
            is_superuser=True
        ),
    ],
    ids=[
        "issuer removed",
        "issuer demoted",
        "issuer deactivated",
        "member removed",
        "member joined another organization",
        "member became an instance admin",
    ],
)
def test_reset_links_end_with_the_admins_right_to_them(
    org: Organization, admin: User, member: User, change
) -> None:
    link = MemberService().password_reset_link(admin, org.id, member.id)
    token = link.url.rpartition("/")[2]
    assert PasswordResetService().user_of(token) == member

    change(org, admin, member)

    with pytest.raises(LinkInvalidError):
        PasswordResetService().user_of(token)


@pytest.mark.parametrize("demote", [True, False])
def test_an_admins_invitations_end_with_the_role(
    org: Organization, admin: User, demote: bool
) -> None:
    """Else a removed admin returns as an admin through their own invitation."""
    second = add_member(org, "second@example.com", MembershipRole.ADMIN)
    back_door = InvitationService().invite(second, org.id, "door@example.com", "admin")
    kept = InvitationService().invite(admin, org.id, "kept@example.com", "member")

    if demote:
        MemberService().change_role(admin, org.id, second.id, "member")
    else:
        MemberService().remove(admin, org.id, second.id)

    with pytest.raises(LinkInvalidError):
        InvitationService().preview(back_door.url.rpartition("/")[2])
    assert InvitationService().preview(kept.url.rpartition("/")[2]).role == "member"
    listed = InvitationService().list_invitations(admin, org.id)
    now = timezone.now()
    assert {item.email: item.expires_at <= now for item in listed} == {
        "door@example.com": True,
        "kept@example.com": False,
    }


def test_promoting_a_member_keeps_every_invitation(
    org: Organization, admin: User
) -> None:
    second = add_member(org, "second@example.com", MembershipRole.ADMIN)
    issued = InvitationService().invite(second, org.id, "pat@example.com", "member")

    MemberService().change_role(admin, org.id, second.id, "admin")

    assert InvitationService().preview(issued.url.rpartition("/")[2])


def test_reset_links_need_every_organization_of_the_member(
    org: Organization, admin: User, member: User
) -> None:
    foreign = create_organization("Foreign")
    Membership.objects.create(user=member, organization=foreign, role="member")

    with pytest.raises(AuthenticationError, match="do not administer"):
        MemberService().password_reset_link(admin, org.id, member.id)


def test_only_instance_admins_reset_instance_admins(
    org: Organization, admin: User
) -> None:
    root = add_member(org, "root@example.com", is_superuser=True)

    with pytest.raises(AuthenticationError, match="instance admin"):
        MemberService().password_reset_link(admin, org.id, root.id)

    admin.is_superuser = True
    admin.save(update_fields=["is_superuser"])
    assert MemberService().password_reset_link(admin, org.id, root.id).url


@pytest.mark.parametrize(
    ("password", "active", "code"),
    [
        ("some-password-value", False, "account_disabled"),
        (None, True, "password_unavailable"),
    ],
)
def test_reset_links_need_an_active_account_with_a_password(
    org: Organization, admin: User, password: str | None, active: bool, code: str
) -> None:
    target = create_user(
        email="target@example.com", password=password, is_active=active
    )
    Membership.objects.create(user=target, organization=org, role="member")

    with pytest.raises(ConflictError) as raised:
        MemberService().password_reset_link(admin, org.id, target.id)

    assert raised.value.code == code
