"""Every migrate seeds the catalog: built-ins follow the code, edits survive."""

from __future__ import annotations

import uuid
from typing import Any

import pytest
from django.core.management.sql import emit_post_migrate_signal
from django.db import DEFAULT_DB_ALIAS
from django.forms.models import model_to_dict

from apps.credentials.models import CredentialService, OrgCredentialServiceActivation
from apps.credentials.services.catalog import NOTION_OAUTH_SERVICE_ID
from apps.organizations.models import Organization
from apps.plugins.bundled import computer_use
from apps.plugins.models import (
    OrgPluginActivation,
    Plugin,
    PluginCredentialRequirement,
    PluginMcpServer,
    PluginSkill,
)
from apps.plugins.services.catalog import (
    NOTION_PLUGIN_ID,
    OPENCURIA_PLUGIN_ID,
    PLAYWRIGHT_MCP_ARGS,
    PLAYWRIGHT_PLUGIN_ID,
)
from apps.runners.models.images import (
    ImageDefinition,
    ImageRevision,
)
from apps.runners.services.catalog import UBUNTU_24_04_ID, WINDOWS_11_ID

pytestmark = pytest.mark.django_db

GITHUB_ID = uuid.UUID("6375b64d-de0e-4876-af7b-b5433e3f6228")


def migrate() -> None:
    """Send ``post_migrate`` exactly like ``migrate`` and ``flush`` do."""
    emit_post_migrate_signal(verbosity=0, interactive=False, db=DEFAULT_DB_ALIAS)


def catalog() -> dict[str, Any]:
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


def test_fresh_database_has_the_catalog_and_seeding_again_changes_nothing():
    assert sorted(CredentialService.objects.values_list("slug", flat=True)) == [
        "claude-oauth-token",
        "github",
        "notion-oauth",
        "openai-codex-auth",
        "openrouter",
        "ssh-key",
    ]
    assert {
        plugin.id: sorted(plugin.mcp_servers.values_list("slug", flat=True))
        for plugin in Plugin.objects.all()
    } == {
        OPENCURIA_PLUGIN_ID: ["mcp"],
        computer_use.PLUGIN_ID: [computer_use.SERVER_SLUG],
        PLAYWRIGHT_PLUGIN_ID: ["playwright"],
        NOTION_PLUGIN_ID: ["notion"],
    }
    requirement = PluginCredentialRequirement.objects.get(plugin_id=NOTION_PLUGIN_ID)
    assert requirement.credential_service_id == NOTION_OAUTH_SERVICE_ID
    assert set(ImageDefinition.objects.values_list("id", flat=True)) == {
        UBUNTU_24_04_ID,
        WINDOWS_11_ID,
    }
    # Seeding never builds, releases or activates anything.
    assert not ImageRevision.objects.exists()
    assert not OrgPluginActivation.objects.exists()

    before = catalog()
    migrate()
    migrate()
    assert catalog() == before


def test_builtins_follow_the_code_while_catalog_edits_survive():
    cua = server(computer_use.PLUGIN_ID, computer_use.SERVER_SLUG)
    cua.runtime_artifact = {"id": computer_use.ARTIFACT_ID, "version": "0.0.1"}
    cua.tool_policy = {}
    cua.save()
    Plugin.objects.filter(id=OPENCURIA_PLUGIN_ID).update(
        description="Old", enabled=False
    )
    PluginMcpServer.objects.create(
        plugin_id=OPENCURIA_PLUGIN_ID, name="Stale", slug="stale"
    )
    playwright = server(PLAYWRIGHT_PLUGIN_ID, "playwright")
    playwright.args = ["-y", "@playwright/mcp@1.0.0"]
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
    opencuria = Plugin.objects.get(id=OPENCURIA_PLUGIN_ID)
    assert opencuria.enabled
    assert opencuria.description.startswith("Lets the agent")
    assert list(opencuria.mcp_servers.values_list("slug", flat=True)) == ["mcp"]
    playwright.refresh_from_db()
    assert playwright.args == ["-y", "@playwright/mcp@1.0.0"] != PLAYWRIGHT_MCP_ARGS
    assert ImageDefinition.objects.get(id=UBUNTU_24_04_ID).packages == ["git"]
    assert CredentialService.objects.get(id=GITHUB_ID).label == "Fine-grained token"


def test_missing_catalog_rows_return_without_duplicating_a_global_slug():
    organization = Organization.objects.create(name="Existing", slug="existing")
    CredentialService.objects.filter(id=GITHUB_ID).delete()
    ImageDefinition.objects.filter(id=WINDOWS_11_ID).delete()
    Plugin.objects.filter(id=PLAYWRIGHT_PLUGIN_ID).delete()
    Plugin.objects.create(name="Own Playwright", slug="playwright")

    migrate()

    github = CredentialService.objects.get(id=GITHUB_ID)
    assert OrgCredentialServiceActivation.objects.filter(
        organization=organization, credential_service=github
    ).exists()
    assert ImageDefinition.objects.get(id=WINDOWS_11_ID).base_distro == "windows:11"
    assert not Plugin.objects.filter(id=PLAYWRIGHT_PLUGIN_ID).exists()
    assert Plugin.objects.get(slug="playwright").name == "Own Playwright"
