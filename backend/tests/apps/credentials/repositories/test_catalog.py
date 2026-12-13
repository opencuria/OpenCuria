"""Tests for persisting the global credential-service catalog."""

from __future__ import annotations

import uuid

import pytest
from django.db import DEFAULT_DB_ALIAS

from apps.credentials.enums import CredentialType
from apps.credentials.models import CredentialService, OrgCredentialServiceActivation
from apps.credentials.repositories.catalog import (
    CredentialCatalogRepository,
    CredentialServiceSeed,
)
from apps.organizations.models import Organization

pytestmark = pytest.mark.django_db


def _seed(slug: str, service_id: uuid.UUID | None = None) -> CredentialServiceSeed:
    return CredentialServiceSeed(
        id=service_id or uuid.uuid4(),
        name=slug.title(),
        slug=slug,
        credential_type=CredentialType.ENV,
        label="Token",
        env_var_name=f"{slug.upper()}_TOKEN",
    )


def test_a_new_service_is_created_and_activated_for_every_organization() -> None:
    """Existing organizations get the new catalog entry."""
    first = Organization.objects.create(name="First", slug="first-catalog")
    second = Organization.objects.create(name="Second", slug="second-catalog")
    seed = _seed("brand-new")

    CredentialCatalogRepository.create_missing([seed], using=DEFAULT_DB_ALIAS)

    service = CredentialService.objects.get(id=seed.id)
    assert (service.slug, service.env_var_name, service.label) == (
        "brand-new",
        "BRAND-NEW_TOKEN",
        "Token",
    )
    assert service.organization_id is None
    assert set(
        OrgCredentialServiceActivation.objects.filter(
            credential_service=service
        ).values_list("organization_id", flat=True)
    ) == {first.id, second.id}


def test_services_staff_edited_are_left_alone() -> None:
    """An existing id or global slug means the row is kept as it is."""
    edited = CredentialService.objects.create(
        name="Edited by staff", slug="edited", credential_type=CredentialType.ENV
    )
    by_slug = CredentialService.objects.create(
        name="Kept slug", slug="kept-slug", credential_type=CredentialType.ENV
    )
    Organization.objects.create(name="Org", slug="org-catalog")

    CredentialCatalogRepository.create_missing(
        [_seed("renamed", edited.id), _seed("kept-slug")], using=DEFAULT_DB_ALIAS
    )

    edited.refresh_from_db()
    assert (edited.name, edited.slug) == ("Edited by staff", "edited")
    assert CredentialService.objects.filter(slug="kept-slug").get() == by_slug
    assert not OrgCredentialServiceActivation.objects.filter(
        credential_service__in=[edited, by_slug]
    ).exists()


def test_an_organization_slug_does_not_hide_a_global_service() -> None:
    """Only global rows count as taken slugs."""
    organization = Organization.objects.create(name="Org", slug="org-owned-catalog")
    CredentialService.objects.create(
        name="Org copy",
        slug="shared-slug",
        organization=organization,
        credential_type=CredentialType.ENV,
    )
    seed = _seed("shared-slug")

    CredentialCatalogRepository.create_missing([seed], using=DEFAULT_DB_ALIAS)

    assert CredentialService.objects.get(id=seed.id).organization_id is None


def test_running_twice_creates_nothing_new() -> None:
    """Seeding is idempotent."""
    Organization.objects.create(name="Org", slug="org-twice")
    seeds = [_seed("twice-a"), _seed("twice-b")]

    CredentialCatalogRepository.create_missing(seeds, using=DEFAULT_DB_ALIAS)
    services = CredentialService.objects.count()
    activations = OrgCredentialServiceActivation.objects.count()
    CredentialCatalogRepository.create_missing(seeds, using=DEFAULT_DB_ALIAS)

    assert CredentialService.objects.count() == services
    assert OrgCredentialServiceActivation.objects.count() == activations
