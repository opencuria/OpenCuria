"""Shipped plugins are written exactly as their seed declares."""

from __future__ import annotations

import uuid
from dataclasses import replace

import pytest
from django.db import DEFAULT_DB_ALIAS

from apps.credentials.enums import CredentialType
from apps.credentials.models import CredentialService
from apps.organizations.models import Organization
from apps.plugins.models import (
    Plugin,
    PluginCredentialRequirement,
    PluginIcon,
    PluginMcpServer,
    PluginSkill,
)
from apps.plugins.repositories.catalog import (
    IconSeed,
    McpServerSeed,
    PluginCatalogRepository,
    PluginSeed,
    RequirementSeed,
    SkillSeed,
)

pytestmark = pytest.mark.django_db

SEED_ID = uuid.UUID("0b8e6d1c-6a43-4c4e-9f0a-1d2c3b4a5f60")


@pytest.fixture
def seed() -> PluginSeed:
    """A seed with two skills, one stdio server and one requirement."""
    service = CredentialService.objects.create(
        name="Seed token",
        slug="seed-token",
        credential_type=CredentialType.ENV,
        env_var_name="SEED_TOKEN",
    )
    return PluginSeed(
        id=SEED_ID,
        slug="seeded",
        name="Seeded",
        description="From the code",
        servers=(
            McpServerSeed(
                slug="tools",
                name="Tools",
                transport="stdio",
                command="npx",
                args=["-y", "tools@1"],
                env={"TOKEN": "{{credential.token}}"},
                resources={"desktop": {"activation": "first_tool"}},
            ),
        ),
        skills=(
            SkillSeed(slug="guide", name="Guide", description="How", body="Do it."),
            SkillSeed(slug="extra", name="Extra", description="", body="More."),
        ),
        requirements=(RequirementSeed(key="token", credential_service_id=service.id),),
    )


def _children(plugin_id: uuid.UUID) -> dict[str, dict[str, uuid.UUID]]:
    return {
        "skills": dict(
            PluginSkill.objects.filter(plugin_id=plugin_id).values_list("slug", "id")
        ),
        "servers": dict(
            PluginMcpServer.objects.filter(plugin_id=plugin_id).values_list(
                "slug", "id"
            )
        ),
        "requirements": dict(
            PluginCredentialRequirement.objects.filter(plugin_id=plugin_id).values_list(
                "key", "id"
            )
        ),
    }


def test_write_creates_a_released_global_plugin_with_its_children(seed) -> None:
    PluginCatalogRepository.write(seed, using=DEFAULT_DB_ALIAS)

    plugin = Plugin.objects.get(id=SEED_ID)
    assert (plugin.organization_id, plugin.owner_id) == (None, None)
    assert (plugin.slug, plugin.name, plugin.description) == (
        "seeded",
        "Seeded",
        "From the code",
    )
    assert plugin.enabled is plugin.published is True
    server = PluginMcpServer.objects.get(plugin=plugin)
    assert (server.command, server.args, server.env) == (
        "npx",
        ["-y", "tools@1"],
        {"TOKEN": "{{credential.token}}"},
    )
    assert server.resources == {"desktop": {"activation": "first_tool"}}
    assert (server.startup_timeout_seconds, server.request_timeout_seconds) == (60, 600)
    assert sorted(_children(SEED_ID)["skills"]) == ["extra", "guide"]
    requirement = PluginCredentialRequirement.objects.get(plugin=plugin)
    assert (requirement.key, requirement.required) == ("token", True)


@pytest.mark.parametrize(
    ("origin", "switches_stay"), [("core", False), ("catalog", True)]
)
def test_write_restores_the_seed_over_edits_and_keeps_child_ids(
    seed, origin: str, switches_stay: bool
) -> None:
    seed = replace(seed, origin=origin)
    PluginCatalogRepository.write(seed, using=DEFAULT_DB_ALIAS)
    before = _children(SEED_ID)
    Plugin.objects.filter(id=SEED_ID).update(
        name="Edited", enabled=False, published=False
    )
    PluginSkill.objects.filter(plugin_id=SEED_ID, slug="guide").update(body="Edited")
    PluginSkill.objects.create(plugin_id=SEED_ID, slug="added", name="Added", body="x")
    changed = replace(
        seed,
        name="Seeded v2",
        skills=(replace(seed.skills[0], body="Do it better."),),
        servers=(replace(seed.servers[0], args=["-y", "tools@2"]),),
        requirements=(),
    )

    PluginCatalogRepository.write(changed, using=DEFAULT_DB_ALIAS)

    plugin = Plugin.objects.get(id=SEED_ID)
    assert (plugin.name, plugin.origin) == ("Seeded v2", origin)
    # Staff switches of catalog plugins stay; core plugins are always on.
    assert plugin.enabled is plugin.published is (not switches_stay)
    after = _children(SEED_ID)
    assert after["skills"] == {"guide": before["skills"]["guide"]}
    assert after["servers"] == before["servers"]
    assert after["requirements"] == {}
    assert PluginSkill.objects.get(plugin_id=SEED_ID).body == "Do it better."
    assert PluginMcpServer.objects.get(plugin_id=SEED_ID).args == ["-y", "tools@2"]


def test_an_organization_plugin_does_not_hold_the_global_slug(seed) -> None:
    organization = Organization.objects.create(name="Org", slug="org-seed")
    Plugin.objects.create(organization=organization, name="Org copy", slug="seeded")

    PluginCatalogRepository.write(seed, using=DEFAULT_DB_ALIAS)

    plugin = Plugin.objects.get(id=SEED_ID)
    assert (plugin.organization_id, plugin.name) == (None, "Seeded")
    assert sorted(_children(SEED_ID)["skills"]) == ["extra", "guide"]
    assert list(_children(SEED_ID)["requirements"]) == ["token"]


def test_write_leaves_a_taken_global_slug_alone(seed) -> None:
    own = Plugin.objects.create(name="Own seeded", slug="seeded")

    PluginCatalogRepository.write(seed, using=DEFAULT_DB_ALIAS)

    assert not Plugin.objects.filter(id=SEED_ID).exists()
    assert Plugin.objects.get(slug="seeded", organization__isnull=True) == own
    assert _children(own.id) == {"skills": {}, "servers": {}, "requirements": {}}


def test_write_stores_the_icon_once_per_hash(seed) -> None:
    icon = IconSeed(sha256="a" * 64, content_type="image/png", data=b"png")
    PluginCatalogRepository.write(replace(seed, icon=icon), using=DEFAULT_DB_ALIAS)
    PluginCatalogRepository.write(
        replace(seed, id=uuid.uuid4(), slug="twin", icon=icon), using=DEFAULT_DB_ALIAS
    )

    assert PluginIcon.objects.filter(sha256="a" * 64).count() == 1
    plugin = Plugin.objects.get(id=SEED_ID)
    assert plugin.icon is not None
    assert bytes(plugin.icon.data) == b"png"
