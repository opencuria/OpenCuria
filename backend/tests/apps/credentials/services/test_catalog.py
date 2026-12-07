"""Tests for the global credential-service catalog seeded after migrate."""

from __future__ import annotations

import pytest
from django.apps import apps
from django.apps.registry import Apps
from django.db import DEFAULT_DB_ALIAS

from apps.credentials.models import CredentialService
from apps.credentials.services import catalog
from apps.credentials.services.catalog import (
    CREDENTIAL_SERVICES,
    NOTION_OAUTH_SERVICE_ID,
    seed,
    seed_credential_services,
)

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
    assert stored[NOTION_OAUTH_SERVICE_ID].oauth_server_url == (
        "https://mcp.notion.com/mcp"
    )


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
