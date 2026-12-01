"""Persistence of the built-in and catalog plugins."""

from __future__ import annotations

from dataclasses import asdict
from typing import TYPE_CHECKING

from django.db import transaction

from .models import Plugin, PluginCredentialRequirement, PluginMcpServer, PluginSkill

if TYPE_CHECKING:
    from .catalog import PluginSeed


class PluginCatalogRepository:
    """Write seeded global plugins with their skills, servers and requirements."""

    @staticmethod
    def write(seed: PluginSeed, *, using: str) -> None:
        """Make a built-in plugin exactly the seed, whatever changed in between."""
        with transaction.atomic(using=using):
            plugin, _ = Plugin.objects.using(using).update_or_create(
                id=seed.id, defaults=_plugin_fields(seed)
            )
            _write_children(plugin, seed, using)

    @staticmethod
    def create_missing(seed: PluginSeed, *, using: str) -> None:
        """Create a catalog plugin whose id and global slug are both unused."""
        plugins = Plugin.objects.using(using)
        with transaction.atomic(using=using):
            global_slug = plugins.filter(
                slug=seed.slug, organization__isnull=True, owner__isnull=True
            )
            if plugins.filter(id=seed.id).exists() or global_slug.exists():
                return
            plugin = plugins.create(id=seed.id, **_plugin_fields(seed))
            _write_children(plugin, seed, using)


def _plugin_fields(seed: PluginSeed) -> dict:
    return {
        "organization": None,
        "owner": None,
        "name": seed.name,
        "slug": seed.slug,
        "description": seed.description,
        "enabled": True,
        "published": True,
    }


def _write_children(plugin: Plugin, seed: PluginSeed, using: str) -> None:
    """Upsert the seed's children by slug/key and delete all others."""
    children = (
        (PluginSkill, "slug", seed.skills),
        (PluginMcpServer, "slug", seed.servers),
        (PluginCredentialRequirement, "key", seed.requirements),
    )
    for model, key, rows in children:
        objects = model.objects.using(using)
        for row in rows:
            fields = asdict(row)
            objects.update_or_create(
                plugin=plugin, **{key: fields.pop(key)}, defaults=fields
            )
        objects.filter(plugin=plugin).exclude(
            **{f"{key}__in": [getattr(row, key) for row in rows]}
        ).delete()
