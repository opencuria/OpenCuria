"""Persistence of the built-in and catalog plugins."""

from __future__ import annotations

import uuid
from dataclasses import asdict, dataclass, field

from django.db import transaction

from apps.plugins.models import (
    JsonObject,
    Plugin,
    PluginCredentialRequirement,
    PluginMcpServer,
    PluginSkill,
)


@dataclass(frozen=True)
class SkillSeed:
    """A skill of a seeded plugin."""

    slug: str
    name: str
    description: str
    body: str
    position: int = 0


@dataclass(frozen=True)
class McpServerSeed:
    """An MCP server of a seeded plugin; every field is written."""

    slug: str
    name: str
    transport: str
    command: str = ""
    args: list[str] = field(default_factory=list[str])
    cwd: str = "/workspace"
    env: dict[str, str] = field(default_factory=dict[str, str])
    url: str = ""
    headers: dict[str, str] = field(default_factory=dict[str, str])
    auth_type: str = "none"
    oauth_requirement_key: str = ""
    resources: JsonObject = field(default_factory=JsonObject)
    tool_policy: JsonObject = field(default_factory=JsonObject)
    runtime_artifact: JsonObject = field(default_factory=JsonObject)
    startup_timeout_seconds: int = 60
    request_timeout_seconds: int = 600


@dataclass(frozen=True)
class RequirementSeed:
    """A credential requirement of a seeded plugin."""

    key: str
    credential_service_id: uuid.UUID
    description: str = ""
    required: bool = True


@dataclass(frozen=True)
class PluginSeed:
    """A global plugin with its skills, MCP servers and requirements."""

    id: uuid.UUID
    slug: str
    name: str
    description: str
    servers: tuple[McpServerSeed, ...]
    skills: tuple[SkillSeed, ...] = ()
    requirements: tuple[RequirementSeed, ...] = ()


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


def _plugin_fields(seed: PluginSeed) -> dict[str, object]:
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
