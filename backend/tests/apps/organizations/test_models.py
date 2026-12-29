"""Tests for the organization models and the ownership keys other apps use."""

from __future__ import annotations

import pytest
from django.db import IntegrityError, transaction
from django.utils import timezone

from apps.credentials.enums import CredentialType
from apps.credentials.models import CredentialService
from apps.notifications.models import MobileDevice
from apps.organizations.models import (
    Invitation,
    Membership,
    MembershipRole,
    Organization,
)
from tests.apps.accounts.factories import create_user

pytestmark = pytest.mark.django_db


def _org(slug: str) -> Organization:
    return Organization.objects.create(name=slug.title(), slug=slug)


def test_new_organizations_keep_two_image_versions_and_no_auto_stop() -> None:
    """Defaults: two retained image versions, no inactivity policy."""
    organization = _org("defaults")
    organization.refresh_from_db()

    assert organization.image_versions_to_keep == 2
    assert organization.workspace_auto_stop_timeout_minutes is None
    assert str(organization) == "Defaults"


def test_organizations_are_listed_by_name() -> None:
    """The default ordering is alphabetical."""
    _org("zulu")
    _org("alpha")

    assert [org.slug for org in Organization.objects.all()] == ["alpha", "zulu"]


def test_slugs_are_unique() -> None:
    """Two organizations never share a slug."""
    _org("taken")

    with pytest.raises(IntegrityError), transaction.atomic():
        _org("taken")


def test_a_user_has_one_membership_per_organization() -> None:
    """A second membership in the same organization is refused."""
    user = create_user("member@example.com")
    organization = _org("members")
    membership = Membership.objects.create(user=user, organization=organization)

    assert membership.role == MembershipRole.MEMBER
    assert str(membership) == "member@example.com → Members (member)"
    with pytest.raises(IntegrityError), transaction.atomic():
        Membership.objects.create(
            user=user, organization=organization, role=MembershipRole.ADMIN
        )


def test_owned_rows_are_deleted_with_their_organization_or_user() -> None:
    """owning_organization and owning_user cascade."""
    user = create_user("device@example.com")
    first, second = _org("first"), _org("second")
    MobileDevice.objects.create(user=user, organization=first, platform="ios")
    kept = MobileDevice.objects.create(user=user, organization=second, platform="ios")

    first.delete()
    assert list(MobileDevice.objects.values_list("id", flat=True)) == [kept.id]

    user.delete()
    assert not MobileDevice.objects.exists()


def test_optional_organization_rows_are_global_or_deleted_with_their_org() -> None:
    """optional_organization allows null (global) and cascades when set."""
    organization = _org("catalog")
    CredentialService.objects.create(
        name="Org token",
        slug="org-token",
        organization=organization,
        credential_type=CredentialType.ENV,
    )
    global_service = CredentialService.objects.create(
        name="Global token", slug="global-token", credential_type=CredentialType.ENV
    )

    owned = CredentialService.objects.filter(organization=organization)
    assert [service.slug for service in owned] == ["org-token"]
    organization.delete()

    remaining = set(CredentialService.objects.values_list("slug", flat=True))
    assert "org-token" not in remaining
    assert global_service.slug in remaining


def test_invitations_name_their_address_and_outlive_their_inviter() -> None:
    organization = _org("invites")
    inviter = create_user(email="inviter@example.com")
    invitation = Invitation.objects.create(
        organization=organization,
        email="pat@example.com",
        role=MembershipRole.ADMIN,
        token_hash="a" * 64,
        invited_by=inviter,
        expires_at=timezone.now(),
    )

    assert str(invitation) == f"pat@example.com → {organization} (admin)"
    inviter.delete()
    invitation.refresh_from_db()
    assert invitation.invited_by is None
    organization.delete()
    assert not Invitation.objects.exists()
