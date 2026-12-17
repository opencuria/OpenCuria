"""Persistence of the global credential-service catalog."""

from __future__ import annotations

import uuid
from collections.abc import Iterable
from dataclasses import asdict, dataclass, replace

from django.db import transaction
from django.db.models import QuerySet

from apps.credentials.enums import CredentialType
from apps.credentials.models import CredentialService, OrgCredentialServiceActivation
from apps.organizations.models import Organization


@dataclass(frozen=True)
class CredentialServiceSeed:
    """One global credential service of the catalog."""

    id: uuid.UUID
    name: str
    slug: str
    credential_type: str
    label: str
    description: str = ""
    env_var_name: str = ""
    target_path: str = ""
    oauth_server_url: str = ""


def _create_activated(seed: CredentialServiceSeed, *, using: str) -> CredentialService:
    """Create a global service and activate it for every existing organization."""
    service = CredentialService.objects.using(using).create(**asdict(seed))
    OrgCredentialServiceActivation.objects.using(using).bulk_create(
        [
            OrgCredentialServiceActivation(
                organization_id=organization_id, credential_service=service
            )
            for organization_id in Organization.objects.using(using).values_list(
                "id", flat=True
            )
        ],
        ignore_conflicts=True,
    )
    return service


def _global(using: str) -> QuerySet[CredentialService]:
    return CredentialService.objects.using(using).filter(
        organization__isnull=True, owner__isnull=True
    )


class CredentialCatalogRepository:
    """Create catalog services without touching rows staff already edited."""

    @staticmethod
    def create_missing(seeds: Iterable[CredentialServiceSeed], *, using: str) -> None:
        """Create services whose id and global slug are both unused."""
        services = CredentialService.objects.using(using)
        with transaction.atomic(using=using):
            for seed in seeds:
                global_slug = _global(using).filter(slug=seed.slug)
                if services.filter(id=seed.id).exists() or global_slug.exists():
                    continue
                _create_activated(seed, using=using)

    @staticmethod
    def ensure_oauth_service(seed: CredentialServiceSeed, *, using: str) -> uuid.UUID:
        """Return the global MCP OAuth service of the seed's URL, creating it.

        An existing global service for the same URL wins whatever its id, so
        credentials connected to it keep working. A taken slug gets a suffix.
        """
        with transaction.atomic(using=using):
            existing = (
                _global(using)
                .filter(
                    credential_type=CredentialType.MCP_OAUTH,
                    oauth_server_url=seed.oauth_server_url,
                )
                .order_by("created_at")
                .first()
            )
            if existing is not None:
                return existing.id
            slug, index = seed.slug, 2
            while _global(using).filter(slug=slug).exists():
                slug, index = f"{seed.slug}-{index}", index + 1
            return _create_activated(replace(seed, slug=slug), using=using).id
