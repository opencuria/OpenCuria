"""OrganizationService lookups that other bounded contexts authorize with."""

from __future__ import annotations

import uuid

import pytest

from apps.organizations.models import Membership, MembershipRole, Organization
from apps.organizations.services.organizations import OrganizationService
from common.exceptions import AuthenticationError, NotFoundError
from tests.apps.accounts.factories import create_user


@pytest.fixture
def org_member():
    """Return an organization and an active admin member of it."""
    org = Organization.objects.create(name="Lookup Org", slug="lookup-org")
    user = create_user(
        email=f"member-{uuid.uuid4().hex[:8]}@test.local", password="secret"
    )
    Membership.objects.create(user=user, organization=org, role=MembershipRole.ADMIN)
    return org, user


@pytest.mark.django_db
def test_require_organization_returns_existing_and_rejects_unknown(org_member):
    org, _ = org_member
    service = OrganizationService()

    assert service.require_organization(org.id) == org
    unknown = uuid.uuid4()
    with pytest.raises(NotFoundError) as exc_info:
        service.require_organization(unknown)
    assert exc_info.value.message == f"Organization '{unknown}' not found"


@pytest.mark.django_db
def test_deactivated_users_keep_membership_but_lose_active_access(org_member):
    org, user = org_member
    user.is_active = False
    user.save(update_fields=["is_active"])
    service = OrganizationService()

    assert service.get_membership(user.id, org.id) is not None
    assert service.get_active_membership(user.id, org.id) is None
    with pytest.raises(AuthenticationError, match="Active organization membership"):
        service.require_active_membership(user.id, org.id)
    # REST authorization (also reached with API keys) treats them as outsiders.
    with pytest.raises(NotFoundError):
        service.require_membership(user, org.id)
    with pytest.raises(NotFoundError):
        service.require_admin(user, org.id)

    user.is_active = True
    user.save(update_fields=["is_active"])
    assert service.require_admin(user, org.id) == org


@pytest.mark.django_db
def test_non_members_have_no_membership(org_member):
    org, _ = org_member
    outsider = create_user(email="outsider@test.local", password="secret")
    service = OrganizationService()

    assert service.get_membership(outsider.id, org.id) is None
    assert service.get_active_membership(outsider.id, org.id) is None
    with pytest.raises(AuthenticationError, match="Active organization membership"):
        service.require_active_membership(outsider.id, org.id)


@pytest.mark.django_db
def test_the_bootstrap_organization_is_created_or_gets_its_admin():
    service = OrganizationService()
    owner = create_user(email="owner@test.local", password="secret")
    other = create_user(email="other@test.local", password="secret")

    created = service.ensure_admin_organization(name="Default Org", user=owner)
    assert created.slug == "default-org"
    assert service.get_user_role(owner, created.id) == MembershipRole.ADMIN

    Membership.objects.create(
        user=other, organization=created, role=MembershipRole.MEMBER
    )
    again = service.ensure_admin_organization(name="Default  Org", user=other)
    assert again == created
    assert service.get_user_role(other, created.id) == MembershipRole.ADMIN
    stranger = create_user(email="stranger@test.local", password="secret")
    service.ensure_admin_organization(name="default org", user=stranger)
    assert service.get_user_role(stranger, created.id) == MembershipRole.ADMIN
    assert Organization.objects.filter(slug="default-org").count() == 1
