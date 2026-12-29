"""Every migrate seeds the shipped plugins: code and lock rule, staff switches stay."""

from __future__ import annotations

import uuid
from dataclasses import replace
from typing import Any

import pytest
from django.core.management.sql import emit_post_migrate_signal
from django.db import DEFAULT_DB_ALIAS
from django.forms.models import model_to_dict

from apps.credentials.models import CredentialService, OrgCredentialServiceActivation
from apps.credentials.services.catalog import WEBSITE_LOGIN_SERVICE_ID
from apps.organizations.models import Organization
from apps.plugins.bundled import apps as bundled_apps
from apps.plugins.bundled import computer_use, control
from apps.plugins.models import (
    OrgPluginActivation,
    Plugin,
    PluginCredentialRequirement,
    PluginMcpServer,
    PluginSkill,
)
from apps.plugins.services import catalog
from apps.plugins.services.catalog import (
    CATALOG,
    NOTION_PLUGIN_ID,
    PLAYWRIGHT_PLUGIN_ID,
    guest_overrides,
    resolve_entry,
    seed_plugins,
)
from apps.plugins.services.catalog_lock import (
    CatalogLock,
    CatalogLockError,
    LockedServer,
    read_catalog_lock,
)
from apps.runners.models.images import ImageDefinition, ImageRevision
from apps.runners.services.catalog import UBUNTU_24_04_ID, WINDOWS_11_ID
from common.guest_os import WINDOWS

pytestmark = pytest.mark.django_db

GITHUB_ID = uuid.UUID("6375b64d-de0e-4876-af7b-b5433e3f6228")
PLAYWRIGHT = next(entry for entry in CATALOG if entry.id == PLAYWRIGHT_PLUGIN_ID)
HIGGSFIELD = next(entry for entry in CATALOG if not entry.in_registry)


def migrate() -> None:
    """Send ``post_migrate`` exactly like ``migrate`` and ``flush`` do."""
    emit_post_migrate_signal(verbosity=0, interactive=False, db=DEFAULT_DB_ALIAS)


def snapshot() -> dict[str, Any]:
    """Every catalog row with its id and editable fields (no timestamps)."""
    models = (
        CredentialService,
        Plugin,
        PluginSkill,
        PluginMcpServer,
        PluginCredentialRequirement,
        ImageDefinition,
    )
    return {
        model.__name__: {
            row.id: model_to_dict(row) for row in model.objects.order_by("pk")
        }
        for model in models
    }


def server(plugin_id: uuid.UUID, slug: str) -> PluginMcpServer:
    return PluginMcpServer.objects.get(plugin_id=plugin_id, slug=slug)


def test_fresh_database_has_core_plugins_and_the_locked_catalog():
    origins = {
        plugin.slug: plugin.origin
        for plugin in Plugin.objects.filter(owner=None, organization=None)
    }
    assert origins == {
        "computer-use": "core",
        "apps": "core",
        "opencuria": "catalog",
        "notion": "catalog",
        "playwright": "catalog",
        "linear": "catalog",
        "sentry": "catalog",
        "higgsfield": "catalog",
        "documents": "catalog",
    }
    notion = Plugin.objects.get(id=NOTION_PLUGIN_ID)
    assert (notion.registry_name, notion.registry_version) == (
        "com.notion/mcp",
        "1.2.0",
    )
    assert notion.icon is not None
    assert notion.icon.content_type == "image/svg+xml"
    requirement = PluginCredentialRequirement.objects.get(plugin=notion)
    assert requirement.key == "notion_oauth"
    assert requirement.credential_service.credential_type == "mcp_oauth"
    assert requirement.credential_service.oauth_server_url == (
        "https://mcp.notion.com/mcp"
    )
    assert server(NOTION_PLUGIN_ID, "notion").auth_type == "oauth"
    playwright = server(PLAYWRIGHT_PLUGIN_ID, "playwright")
    assert playwright.args[:2] == ["-y", f"@playwright/mcp@{PLAYWRIGHT.version}"]
    assert "@latest" not in " ".join(playwright.args)
    # Linux attaches to the workspace's shared browser instead of its own.
    assert playwright.args[2:4] == ["--cdp-endpoint", "http://127.0.0.1:39222"]
    assert "--isolated" not in playwright.args
    assert playwright.tool_policy["shared_browser"] is True
    website_login = CredentialService.objects.get(id=WEBSITE_LOGIN_SERVICE_ID)
    assert (website_login.slug, website_login.credential_type) == (
        "website-login",
        "website_login",
    )
    assert set(ImageDefinition.objects.values_list("id", flat=True)) == {
        UBUNTU_24_04_ID,
        WINDOWS_11_ID,
    }
    # Seeding never builds, releases or activates anything.
    assert not ImageRevision.objects.exists()
    assert not OrgPluginActivation.objects.exists()

    before = snapshot()
    migrate()
    migrate()
    assert snapshot() == before


def test_a_hosted_server_outside_the_registry_seeds_as_an_oauth_remote():
    plugin = Plugin.objects.get(id=HIGGSFIELD.id)
    assert (plugin.slug, plugin.name, plugin.category) == (
        "higgsfield",
        "Higgsfield",
        "design",
    )
    assert plugin.description == HIGGSFIELD.description
    assert plugin.website_url == "https://higgsfield.ai/mcp"
    # Only registry entries are named as a plugin's source.
    assert (plugin.registry_name, plugin.registry_version) == ("", "")
    assert plugin.icon is not None
    assert plugin.icon.content_type == "image/png"
    assert not PluginSkill.objects.filter(plugin=plugin).exists()
    remote = server(plugin.id, "higgsfield")
    assert (remote.transport, remote.url) == (
        "streamable_http",
        "https://mcp.higgsfield.ai/mcp",
    )
    assert (remote.auth_type, remote.oauth_requirement_key) == (
        "oauth",
        "higgsfield_oauth",
    )
    assert (remote.command, remote.args, remote.headers) == ("", [], {})
    assert remote.request_timeout_seconds == 600
    requirement = PluginCredentialRequirement.objects.get(plugin=plugin)
    assert requirement.key == "higgsfield_oauth"
    assert requirement.credential_service.credential_type == "mcp_oauth"
    assert requirement.credential_service.oauth_server_url == (
        "https://mcp.higgsfield.ai/mcp"
    )


def test_the_lock_must_hold_the_document_of_a_server_outside_the_registry():
    locked = read_catalog_lock().servers[HIGGSFIELD.registry_name]
    assert locked.server == HIGGSFIELD.server_document()
    resolved = resolve_entry(HIGGSFIELD, locked)
    assert (resolved.title, resolved.slug) == ("Higgsfield", "higgsfield")

    edited = replace(HIGGSFIELD, remote_url="https://mcp.higgsfield.ai/v2")
    with pytest.raises(CatalogLockError, match="changed since it was locked"):
        resolve_entry(edited, locked)
    with pytest.raises(CatalogLockError, match="comes from the registry"):
        PLAYWRIGHT.server_document()


def test_apps_and_control_split_opencurias_tools():
    apps_server = server(bundled_apps.PLUGIN_ID, bundled_apps.SERVER_SLUG)
    control_server = server(control.PLUGIN_ID, control.SERVER_SLUG)
    assert apps_server.transport == control_server.transport == "builtin"
    assert apps_server.tool_policy == {"exposed_tools": list(bundled_apps.TOOLS)}
    assert control_server.tool_policy == {"hidden_tools": list(bundled_apps.TOOLS)}
    assert Plugin.objects.get(id=control.PLUGIN_ID).icon is not None


def test_shipped_definitions_follow_the_code_while_staff_switches_survive():
    cua = server(computer_use.PLUGIN_ID, computer_use.SERVER_SLUG)
    cua.runtime_artifact = {"id": computer_use.ARTIFACT_ID, "version": "0.0.1"}
    cua.tool_policy = {}
    cua.save()
    Plugin.objects.filter(id=control.PLUGIN_ID).update(description="Old", enabled=False)
    Plugin.objects.filter(id=computer_use.PLUGIN_ID).update(published=False)
    PluginMcpServer.objects.create(
        plugin_id=control.PLUGIN_ID, name="Stale", slug="stale"
    )
    playwright = server(PLAYWRIGHT_PLUGIN_ID, "playwright")
    playwright.args = ["-y", "@playwright/mcp@latest"]
    playwright.save()
    ImageDefinition.objects.filter(id=UBUNTU_24_04_ID).update(packages=["git"])
    CredentialService.objects.filter(id=GITHUB_ID).update(label="Fine-grained token")

    migrate()

    cua.refresh_from_db()
    assert cua.runtime_artifact == {
        "id": computer_use.ARTIFACT_ID,
        "version": computer_use.VERSION,
    }
    assert cua.tool_policy == computer_use.TOOL_POLICY
    assert Plugin.objects.get(id=computer_use.PLUGIN_ID).published
    opencuria = Plugin.objects.get(id=control.PLUGIN_ID)
    assert not opencuria.enabled  # A catalog switch staff set stays.
    assert opencuria.description.startswith("Lets the agent manage OpenCuria")
    assert list(opencuria.mcp_servers.values_list("slug", flat=True)) == ["mcp"]
    playwright.refresh_from_db()
    assert f"@playwright/mcp@{PLAYWRIGHT.version}" in playwright.args
    assert ImageDefinition.objects.get(id=UBUNTU_24_04_ID).packages == ["git"]
    assert CredentialService.objects.get(id=GITHUB_ID).label == "Fine-grained token"


def test_missing_catalog_rows_return_without_duplicating_a_global_slug():
    organization = Organization.objects.create(name="Existing", slug="existing")
    CredentialService.objects.filter(id=GITHUB_ID).delete()
    Plugin.objects.filter(id=PLAYWRIGHT_PLUGIN_ID).delete()
    Plugin.objects.create(name="Own Playwright", slug="playwright")
    Plugin.objects.filter(id=NOTION_PLUGIN_ID).delete()

    migrate()

    github = CredentialService.objects.get(id=GITHUB_ID)
    assert OrgCredentialServiceActivation.objects.filter(
        organization=organization, credential_service=github
    ).exists()
    assert not Plugin.objects.filter(id=PLAYWRIGHT_PLUGIN_ID).exists()
    assert Plugin.objects.get(slug="playwright").name == "Own Playwright"
    assert Plugin.objects.get(id=NOTION_PLUGIN_ID).name == "Notion"


def test_an_existing_oauth_service_of_the_same_url_keeps_its_credentials():
    notion_service = PluginCredentialRequirement.objects.get(
        plugin_id=NOTION_PLUGIN_ID
    ).credential_service
    Plugin.objects.filter(id=NOTION_PLUGIN_ID).delete()
    earlier = uuid.UUID("3293653a-257a-4f20-92fb-7d363c7c765f")
    CredentialService.objects.filter(id=notion_service.id).update(id=earlier)

    migrate()

    requirement = PluginCredentialRequirement.objects.get(plugin_id=NOTION_PLUGIN_ID)
    assert requirement.credential_service_id == earlier
    assert (
        CredentialService.objects.filter(
            oauth_server_url="https://mcp.notion.com/mcp"
        ).count()
        == 1
    )


def test_oauth_services_get_a_free_slug_and_reach_every_organization():
    organization = Organization.objects.create(name="Later", slug="later")
    service = PluginCredentialRequirement.objects.get(
        plugin__slug="linear"
    ).credential_service
    PluginCredentialRequirement.objects.filter(credential_service=service).delete()
    service.delete()
    CredentialService.objects.create(
        name="Taken", slug="linear-oauth", credential_type="env"
    )

    migrate()

    fresh = PluginCredentialRequirement.objects.get(
        plugin__slug="linear"
    ).credential_service
    assert fresh.slug == "linear-oauth-2"
    assert OrgCredentialServiceActivation.objects.filter(
        organization=organization, credential_service=fresh
    ).exists()


def test_broken_lock_entries_are_skipped_while_core_plugins_seed(monkeypatch):
    Plugin.objects.filter(origin="catalog").exclude(id=control.PLUGIN_ID).delete()
    lock = read_catalog_lock()
    stale = {
        name: entry if name != PLAYWRIGHT.registry_name else _stale(entry)
        for name, entry in lock.servers.items()
        if name != "app.linear/linear"
    }
    monkeypatch.setattr(
        catalog, "read_catalog_lock", lambda: CatalogLock(stale, lock.skills)
    )
    Plugin.objects.filter(id=bundled_apps.PLUGIN_ID).delete()

    seed_plugins(DEFAULT_DB_ALIAS)

    slugs = set(Plugin.objects.values_list("slug", flat=True))
    assert {"apps", "computer-use", "opencuria", "notion", "sentry"} <= slugs
    assert not {"playwright", "linear"} & slugs


def _stale(entry: LockedServer) -> LockedServer:
    return replace(entry, version="0.0.1")


def test_an_unreadable_lock_seeds_no_registry_integration(monkeypatch):
    Plugin.objects.filter(origin="catalog").exclude(id=control.PLUGIN_ID).delete()

    def unreadable() -> None:
        raise CatalogLockError("broken")

    monkeypatch.setattr(catalog, "read_catalog_lock", unreadable)
    seed_plugins(DEFAULT_DB_ALIAS)
    assert set(
        Plugin.objects.filter(origin="catalog").values_list("slug", flat=True)
    ) == {"opencuria"}


def test_guest_overrides_follow_the_catalog():
    overrides = guest_overrides()
    windows = overrides[("playwright", "playwright")][WINDOWS]
    assert windows.args is not None
    assert windows.args[:2] == ("-y", f"@playwright/mcp@{PLAYWRIGHT.version}")
    assert "msedge" in windows.args
    assert overrides[(computer_use.PLUGIN_SLUG, computer_use.SERVER_SLUG)][
        WINDOWS
    ].unavailable
