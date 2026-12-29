"""Tests for the global credential-service catalog seeded after migrate."""

from __future__ import annotations

import pytest
from django.apps import apps
from django.apps.registry import Apps
from django.db import DEFAULT_DB_ALIAS

from apps.credentials.models import CredentialService, OrgCredentialServiceActivation
from apps.credentials.services import catalog
from apps.credentials.services.catalog import (
    CREDENTIAL_SERVICES,
    ensure_mcp_oauth_service,
    seed,
    seed_credential_services,
)
from apps.organizations.models import Organization

pytestmark = pytest.mark.django_db


def test_every_catalog_service_exists_after_seeding() -> None:
    """The catalog is present with the ids clients and plugins rely on."""
    openrouter = next(e for e in CREDENTIAL_SERVICES if e.slug == "openrouter")
    CredentialService.objects.filter(id=openrouter.id).delete()

    seed_credential_services(DEFAULT_DB_ALIAS)

    stored = {
        service.id: service
        for service in CredentialService.objects.filter(organization__isnull=True)
    }
    for entry in CREDENTIAL_SERVICES:
        assert stored[entry.id].slug == entry.slug
        assert stored[entry.id].credential_type == entry.credential_type


def test_mcp_oauth_services_are_made_once_per_url_for_every_organization() -> None:
    """Catalog integrations get one OAuth service per URL, reused afterwards."""
    organization = Organization.objects.create(name="Acme", slug="acme-oauth")
    url = "https://mcp.acme.test/mcp"

    first = ensure_mcp_oauth_service(
        title="Acme", slug="acme", oauth_server_url=url, using=DEFAULT_DB_ALIAS
    )
    again = ensure_mcp_oauth_service(
        title="Renamed", slug="renamed", oauth_server_url=url, using=DEFAULT_DB_ALIAS
    )

    service = CredentialService.objects.get(id=first)
    assert again == first
    assert (service.name, service.slug, service.label) == (
        "Acme OAuth",
        "acme-oauth",
        "Connect Acme",
    )
    assert (service.credential_type, service.oauth_server_url) == ("mcp_oauth", url)
    assert OrgCredentialServiceActivation.objects.filter(
        organization=organization, credential_service=service
    ).exists()


def test_a_taken_slug_gets_a_suffix_and_other_urls_get_their_own_service() -> None:
    """An OAuth service never takes a global slug another service holds."""
    CredentialService.objects.create(
        name="Taken", slug="beta-oauth", credential_type="env"
    )

    created = ensure_mcp_oauth_service(
        title="Beta",
        slug="beta",
        oauth_server_url="https://mcp.beta.test/mcp",
        using=DEFAULT_DB_ALIAS,
    )
    other = ensure_mcp_oauth_service(
        title="Beta",
        slug="beta",
        oauth_server_url="https://mcp.beta.test/sse",
        using=DEFAULT_DB_ALIAS,
    )

    assert CredentialService.objects.get(id=created).slug == "beta-oauth-2"
    assert CredentialService.objects.get(id=other).slug == "beta-oauth-3"


def test_catalog_slugs_and_ids_are_unique() -> None:
    """Two catalog entries never share an id or a slug."""
    assert len({entry.id for entry in CREDENTIAL_SERVICES}) == len(CREDENTIAL_SERVICES)
    assert len({entry.slug for entry in CREDENTIAL_SERVICES}) == len(
        CREDENTIAL_SERVICES
    )


def test_the_post_migrate_receiver_seeds_while_the_app_has_models(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A migrated app is seeded; an app migrated back to zero is not."""
    calls: list[str] = []
    monkeypatch.setattr(catalog, "seed_credential_services", calls.append)
    config = apps.get_app_config("credentials")

    seed(config, using="db-a")
    seed(config, using="db-b", apps=Apps(installed_apps=()))

    assert calls == ["db-a"]
