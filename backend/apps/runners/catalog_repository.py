"""Persistence of the global image-recipe catalog."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import asdict
from typing import TYPE_CHECKING

from django.db import transaction

from .models import ImageDefinition

if TYPE_CHECKING:
    from .catalog import ImageDefinitionSeed


class ImageCatalogRepository:
    """Create catalog recipes without touching rows staff already edited."""

    @staticmethod
    def create_missing(seeds: Iterable[ImageDefinitionSeed], *, using: str) -> None:
        """Create global recipes whose id and global name are both unused."""
        definitions = ImageDefinition.objects.using(using)
        with transaction.atomic(using=using):
            for seed in seeds:
                global_name = definitions.filter(
                    name=seed.name, organization__isnull=True
                )
                if definitions.filter(id=seed.id).exists() or global_name.exists():
                    continue
                definitions.create(organization=None, **asdict(seed))
