"""Tests for the organization and membership repositories."""

from __future__ import annotations

import uuid

import pytest

from apps.organizations.models import Membership, MembershipRole, Organization
from apps.organizations.repositories import (
    MembershipRepository,
    OrganizationRepository,
)
from tests.apps.accounts.factories import create_user

pytestmark = pytest.mark.django_db


def test_organizations_are_found_by_id_and_slug() -> None:
    """Unknown ids and slugs read as None."""
    organization = OrganizationRepository.create(name="Acme", slug="acme")

    assert OrganizationRepository.get_by_id(organization.id) == organization
    assert OrganizationRepository.get_by_slug("acme") == organization
    assert OrganizationRepository.get_by_id(uuid.uuid4()) is None
    assert OrganizationRepository.get_by_slug("missing") is None


def test_policy_updates_persist_only_their_field() -> None:
    """Auto-stop and image retention are saved independently."""
    organization = OrganizationRepository.create(name="Acme", slug="acme")
    organization.name = "Unsaved"

    OrganizationRepository.update_workspace_auto_stop_timeout(organization, 30)
    OrganizationRepository.update_image_versions_to_keep(organization, 5)

    stored = Organization.objects.get(id=organization.id)
    assert stored.workspace_auto_stop_timeout_minutes == 30
    assert stored.image_versions_to_keep == 5
    assert stored.name == "Acme"

    OrganizationRepository.update_workspace_auto_stop_timeout(organization, None)
    stored.refresh_from_db()
    assert stored.workspace_auto_stop_timeout_minutes is None


def test_organizations_of_a_user_are_listed_once() -> None:
    """Only the user's organizations, without duplicates."""
    user = create_user("lists@example.com")
    other = create_user("other@example.com")
    mine = OrganizationRepository.create(name="Mine", slug="mine")
    theirs = OrganizationRepository.create(name="Theirs", slug="theirs")
    MembershipRepository.create(user=user, organization=mine)
    MembershipRepository.create(user=other, organization=mine)
    MembershipRepository.create(user=other, organization=theirs)

    assert list(OrganizationRepository.list_for_user(user)) == [mine]
    assert [m.organization for m in MembershipRepository.list_for_user(user)] == [mine]


def test_membership_lookups_by_ids_and_rows() -> None:
    """get and get_for_user_and_org find the same membership."""
    user = create_user("lookup@example.com")
    organization = OrganizationRepository.create(name="Acme", slug="acme")
    membership = MembershipRepository.create(
        user=user, organization=organization, role=MembershipRole.ADMIN
    )

    assert MembershipRepository.get(user, organization) == membership
    found = MembershipRepository.get_for_user_and_org(user.id, organization.id)
    assert found == membership
    assert found is not None
    assert found.user == user
    assert (
        MembershipRepository.get_for_user_and_org(user.id, organization.id, lock=True)
        == membership
    )
    assert MembershipRepository.get_for_user_and_org(user.id, uuid.uuid4()) is None


def test_deactivated_users_have_no_active_membership() -> None:
    """Offboarded accounts drop out of active lookups and lists."""
    active = create_user("active@example.com")
    disabled = create_user("disabled@example.com", is_active=False)
    organization = OrganizationRepository.create(name="Acme", slug="acme")
    kept = MembershipRepository.create(user=active, organization=organization)
    MembershipRepository.create(user=disabled, organization=organization)

    assert MembershipRepository.get_active(active, organization) == kept
    assert MembershipRepository.get_active(disabled, organization) is None
    assert MembershipRepository.get(disabled, organization) is not None
    assert MembershipRepository.list_active_for_organization(organization.id) == [kept]


def test_is_admin_checks_the_role_in_that_organization() -> None:
    """Admin in one organization is not admin in another."""
    user = create_user("admin@example.com")
    administered = OrganizationRepository.create(name="A", slug="a")
    joined = OrganizationRepository.create(name="B", slug="b")
    MembershipRepository.create(
        user=user, organization=administered, role=MembershipRole.ADMIN
    )
    MembershipRepository.create(user=user, organization=joined)

    assert MembershipRepository.is_admin(user, administered)
    assert not MembershipRepository.is_admin(user, joined)
    assert not MembershipRepository.is_admin(create_user("x@example.com"), administered)
    assert Membership.objects.get(user=user, organization=joined).role == "member"
