"""Admins list members, change roles, remove members and hand out reset links."""

from __future__ import annotations

import uuid

import pytest
from pytest_django.fixtures import Settings

from apps.accounts.models import User
from apps.accounts.services.password_reset import PasswordResetService
from apps.organizations.models import Membership, MembershipRole, Organization
from apps.organizations.services.members import MemberService
from common.exceptions import (
    AuthenticationError,
    ConflictError,
    InvalidRequestError,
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
