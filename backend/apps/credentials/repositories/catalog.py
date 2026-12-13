"""Persistence of the global credential-service catalog."""

from __future__ import annotations

import uuid
from collections.abc import Iterable
from dataclasses import asdict, dataclass

from django.db import transaction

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


class CredentialCatalogRepository:
    """Create catalog services without touching rows staff already edited."""

    @staticmethod
    def create_missing(seeds: Iterable[CredentialServiceSeed], *, using: str) -> None:
        """Create services whose id and global slug are both unused."""
        services = CredentialService.objects.using(using)
        with transaction.atomic(using=using):
            for seed in seeds:
                global_slug = services.filter(
                    slug=seed.slug, organization__isnull=True, owner__isnull=True
                )
                if services.filter(id=seed.id).exists() or global_slug.exists():
                    continue
                service = services.create(**asdict(seed))
                OrgCredentialServiceActivation.objects.using(using).bulk_create(
                    [
                        OrgCredentialServiceActivation(
                            organization_id=organization_id,
                            credential_service=service,
                        )
                        for organization_id in Organization.objects.using(
                            using
                        ).values_list("id", flat=True)
                    ],
                    ignore_conflicts=True,
                )
