"""The plugin catalogue: complete definitions, org-scoped state, bounded SQL work."""

from __future__ import annotations

import pytest

from apps.credentials.models import CredentialService
from apps.organizations.models import Membership, Organization
from apps.plugins.models import (
    OrgPluginActivation,
    Plugin,
    PluginCredentialRequirement,
    PluginMcpServer,
    PluginSkill,
)
from apps.plugins.services.plugins import PluginService
from tests.apps.accounts.factories import create_user


@pytest.fixture
def catalogue(db):
    """Isolate catalogue size from seeded global plugins."""
    Plugin.objects.all().delete()
    org = Organization.objects.create(name="Catalogue", slug="catalogue")
    foreign = Organization.objects.create(name="Foreign", slug="foreign")
    user = create_user(email="catalogue@example.com")
    Membership.objects.create(user=user, organization=org)
    services = [
        CredentialService.objects.create(
            name=f"Service {index}",
            slug=f"catalogue-{index}",
            credential_type="env",
            env_var_name=f"CATALOGUE_{index}",
        )
        for index in range(2)
    ]
    return org, foreign, user, services


def _plugin(
    org: Organization | None, index: int, services: list[CredentialService]
) -> Plugin:
    """Create nested rows out of display order to exercise repository ordering."""
    plugin = Plugin.objects.create(
        organization=org, name=f"Plugin {index:03}", slug=f"catalogue-{index}"
    )
    for order, name in enumerate(("Zulu", "Alpha")):
        PluginSkill.objects.create(
            plugin=plugin,
            name=name,
            slug=name.lower(),
            body=f"Guide {name}",
            position=1 - order,
        )
        PluginMcpServer.objects.create(
            plugin=plugin,
            name=name,
            slug=name.lower(),
            command="synthetic-mcp",
            args=["--example"],
            env={"TOKEN": "{{credential.example}}"},
            resources={"desktop": {"activation": "first_tool"}},
            startup_timeout_seconds=45,
            request_timeout_seconds=90,
        )
        PluginCredentialRequirement.objects.create(
            plugin=plugin,
            key=name.lower(),
            credential_service=services[order],
            required=order == 0,
            description=f"Requirement {name}",
        )
    return plugin


def test_catalogue_preserves_visibility_components_and_activation(catalogue) -> None:
    """The catalogue exposes ordered definitions with org-scoped state."""
    org, foreign, _, services = catalogue
    global_plugin = _plugin(None, 2, services)
    owned = _plugin(org, 1, services)
    _plugin(foreign, 0, services)
    empty = Plugin.objects.create(
        organization=org, name="Empty", slug="empty", enabled=False, published=False
    )
    OrgPluginActivation.objects.create(organization=org, plugin=global_plugin)
    OrgPluginActivation.objects.create(organization=foreign, plugin=owned)
    service = PluginService()

    rows = service.list_visible(org_id=org.id)

    assert [row["id"] for row in rows] == [empty.id, owned.id, global_plugin.id]
    assert rows[0]["skills"] == rows[0]["mcp_servers"] == []
    assert rows[0]["credential_requirements"] == []
    assert rows[0]["enabled"] is rows[0]["published"] is False
    assert rows[1]["org_enabled"] is False
    assert rows[2]["org_enabled"] is True
    assert rows[1]["is_global"] is False
    assert rows[2]["is_global"] is True
    for row in rows[1:]:
        assert [skill["name"] for skill in row["skills"]] == ["Alpha", "Zulu"]
        assert [skill["body"] for skill in row["skills"]] == [
            "Guide Alpha",
            "Guide Zulu",
        ]
        assert [server["name"] for server in row["mcp_servers"]] == ["Alpha", "Zulu"]
        assert row["mcp_servers"][0]["resources"] == {
            "desktop": {"activation": "first_tool"}
        }
        assert row["mcp_servers"][0]["env"] == {"TOKEN": "{{credential.example}}"}
        assert [req["key"] for req in row["credential_requirements"]] == [
            "alpha",
            "zulu",
        ]
        assert [req["service_name"] for req in row["credential_requirements"]] == [
            "Service 1",
            "Service 0",
        ]
        assert [req["required"] for req in row["credential_requirements"]] == [
            False,
            True,
        ]


@pytest.mark.parametrize("count", [1, 12, 50])
def test_catalogue_query_count_is_bounded(
    catalogue, count: int, django_assert_num_queries
) -> None:
    """Relation and activation reads stay constant as the catalogue grows.

    Plugins, skills, skill files, MCP servers, requirements, settings and
    the organization's releases.
    """
    org, _, _, services = catalogue
    for index in range(count):
        _plugin(org if index % 2 else None, index, services)

    with django_assert_num_queries(7):
        rows = PluginService().list_visible(org_id=org.id)

    assert len(rows) == count
    assert all(len(row["credential_requirements"]) == 2 for row in rows)
