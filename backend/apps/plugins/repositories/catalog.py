"""Persistence of the plugins OpenCuria ships (core and catalog)."""

from __future__ import annotations

import hashlib
import uuid
from dataclasses import asdict, dataclass, field

from django.db import transaction

from apps.plugins.enums import PluginSetupStatus
from apps.plugins.models import (
    ConfigMap,
    JsonObject,
    Plugin,
    PluginCredentialRequirement,
    PluginIcon,
    PluginMcpServer,
    PluginOrigin,
    PluginSkill,
    WorkspacePluginSetup,
)
from apps.plugins.repositories.skill_files import (
    FileRow,
    PluginSkillFileRepository,
    SkillBlobRepository,
)


@dataclass(frozen=True)
class FileSeed:
    """A supporting file of a seeded skill folder."""

    path: str
    data: bytes
    executable: bool = False


@dataclass(frozen=True)
class SkillSeed:
    """A skill of a seeded plugin, with the supporting files of its folder."""

    slug: str
    name: str
    description: str
    body: str
    position: int = 0
    license: str = ""
    compatibility: str = ""
    metadata: dict[str, str] = field(default_factory=dict[str, str])
    allowed_tools: str = ""
    source_url: str = ""
    files: tuple[FileSeed, ...] = ()


@dataclass(frozen=True)
class McpServerSeed:
    """An MCP server of a seeded plugin; every field is written."""

    slug: str
    name: str
    transport: str
    command: str = ""
    args: list[str] = field(default_factory=list[str])
    cwd: str = "/workspace"
    env: ConfigMap = field(default_factory=ConfigMap)
    url: str = ""
    headers: ConfigMap = field(default_factory=ConfigMap)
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
class IconSeed:
    """A sanitized icon of a shipped plugin."""

    sha256: str
    content_type: str
    data: bytes


@dataclass(frozen=True)
class PluginSeed:
    """A shipped plugin with its skills, MCP servers and requirements."""

    id: uuid.UUID
    slug: str
    name: str
    description: str
    servers: tuple[McpServerSeed, ...]
    origin: str = PluginOrigin.CATALOG.value
    skills: tuple[SkillSeed, ...] = ()
    requirements: tuple[RequirementSeed, ...] = ()
    registry_name: str = ""
    registry_version: str = ""
    website_url: str = ""
    repository_url: str = ""
    icon: IconSeed | None = None
    category: str = ""
    setup_script_linux: str = ""
    setup_script_windows: str = ""
    setup_timeout_seconds: int = 900


class PluginCatalogRepository:
    """Write shipped plugins with their skills, servers and requirements."""

    @staticmethod
    def write(seed: PluginSeed, *, using: str) -> None:
        """Make a shipped plugin exactly the seed, whatever changed in between.

        Core plugins are always enabled and published; catalog plugins keep
        those staff switches. A catalog plugin whose id is new but whose
        slug another global plugin already uses is left out.
        """
        plugins = Plugin.objects.using(using)
        with transaction.atomic(using=using):
            existing = plugins.filter(id=seed.id).first()
            if (
                existing is None
                and plugins.filter(
                    slug=seed.slug, organization__isnull=True, owner__isnull=True
                ).exists()
            ):
                return
            fields = _plugin_fields(seed, using)
            if existing is not None and seed.origin == PluginOrigin.CATALOG.value:
                fields["enabled"] = existing.enabled
                fields["published"] = existing.published
            plugin, _ = plugins.update_or_create(id=seed.id, defaults=fields)
            _write_children(plugin, seed, using)
            _write_skill_files(plugin, seed, using)
            scripts = (seed.setup_script_linux, seed.setup_script_windows)
            if existing is not None and scripts != (
                existing.setup_script_linux,
                existing.setup_script_windows,
            ):
                # A new setup version runs again wherever it ran.
                WorkspacePluginSetup.objects.using(using).filter(
                    plugin_id=plugin.id
                ).update(status=PluginSetupStatus.PENDING.value, attempts=0)


def _icon(seed: IconSeed | None, using: str) -> PluginIcon | None:
    if seed is None:
        return None
    icon, _ = PluginIcon.objects.using(using).get_or_create(
        sha256=seed.sha256,
        defaults={"content_type": seed.content_type, "data": seed.data},
    )
    return icon


def _plugin_fields(seed: PluginSeed, using: str) -> dict[str, object]:
    return {
        "organization": None,
        "owner": None,
        "origin": seed.origin,
        "name": seed.name,
        "slug": seed.slug,
        "description": seed.description,
        "registry_name": seed.registry_name,
        "registry_version": seed.registry_version,
        "website_url": seed.website_url,
        "repository_url": seed.repository_url,
        "icon": _icon(seed.icon, using),
        "category": seed.category,
        "setup_script_linux": seed.setup_script_linux,
        "setup_script_windows": seed.setup_script_windows,
        "setup_timeout_seconds": seed.setup_timeout_seconds,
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
            fields.pop("files", None)
            objects.update_or_create(
                plugin=plugin, **{key: fields.pop(key)}, defaults=fields
            )
        objects.filter(plugin=plugin).exclude(
            **{f"{key}__in": [getattr(row, key) for row in rows]}
        ).delete()


def _write_skill_files(plugin: Plugin, seed: PluginSeed, using: str) -> None:
    """Make every seeded skill's folder exactly its seed's files."""
    skills = {
        skill.slug: skill
        for skill in PluginSkill.objects.using(using).filter(plugin=plugin)
    }
    for skill_seed in seed.skills:
        skill = skills.get(skill_seed.slug)
        if skill is None:
            continue
        rows: list[FileRow] = []
        for item in skill_seed.files:
            sha = hashlib.sha256(item.data).hexdigest()
            SkillBlobRepository.store(sha256=sha, data=item.data, using=using)
            rows.append(FileRow(path=item.path, sha256=sha, executable=item.executable))
        PluginSkillFileRepository.replace_for_skill(skill, rows, using=using)
