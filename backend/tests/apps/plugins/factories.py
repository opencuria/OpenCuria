"""Plugin catalogues for runtime snapshot and run preparation tests."""

from __future__ import annotations

import uuid

from apps.credentials.models import Credential, CredentialService
from apps.organizations.models import Organization
from apps.plugins.models import (
    OrgPluginActivation,
    OrgPluginOptOut,
    Plugin,
    PluginCredentialRequirement,
    PluginMcpServer,
    PluginSkill,
    WorkspacePluginActivation,
)
from apps.runners.models.runners import Runner
from apps.runners.models.workspaces import Workspace
from common.utils import encrypt_value
from tests.apps.accounts.factories import create_user
from tests.apps.runners.factories import create_workspace

RuntimeCatalogue = tuple[Organization, Organization, Workspace, list[CredentialService]]


def create_runtime_catalogue() -> RuntimeCatalogue:
    """Keep seeded plugins out of query-count and selection assertions."""
    Plugin.objects.all().delete()
    org = Organization.objects.create(name="Runtime", slug="runtime")
    foreign = Organization.objects.create(name="Foreign", slug="foreign")
    owner = create_user(email="runtime@example.test")
    runner = Runner.objects.create(organization=org, api_token_hash=uuid.uuid4().hex)
    workspace = create_workspace(runner=runner, created_by=owner)
    services = [
        CredentialService.objects.create(
            name="Token", slug="runtime-token", credential_type="env"
        ),
        CredentialService.objects.create(
            name="OAuth",
            slug="runtime-oauth",
            credential_type="mcp_oauth",
            oauth_server_url="https://example.test/mcp",
        ),
    ]
    workspace.credentials.add(
        Credential.objects.create(
            organization=org,
            service=services[0],
            name="Runtime token",
            encrypted_value=encrypt_value("synthetic-token"),
        )
    )
    return org, foreign, workspace, services


def create_runtime_plugin(
    workspace: Workspace,
    services: list[CredentialService],
    index: int,
    *,
    org: Organization | None = None,
) -> Plugin:
    """Create effective plugins with interleaved component names and bindings."""
    plugin = Plugin.objects.create(
        organization=org, name=f"Plugin {index:03}", slug=f"runtime-{index}"
    )
    OrgPluginActivation.objects.create(
        organization=workspace.organization, plugin=plugin
    )
    WorkspacePluginActivation.objects.create(workspace=workspace, plugin=plugin)
    for position, name in [(0, "Zulu"), (1, "Middle"), (0, "Alpha")]:
        PluginSkill.objects.create(
            plugin=plugin,
            name=name,
            slug=name.lower(),
            position=position,
            body=f"Guide for {plugin.slug}: {name}",
        )
    PluginMcpServer.objects.create(
        plugin=plugin,
        name="Zulu",
        slug="stdio",
        command="synthetic-mcp",
        args=["--example"],
        cwd="/workspace/tools",
        env={"TOKEN": "{{credential.api_key}}"},
        resources={"desktop": {"activation": "first_tool"}},
        startup_timeout_seconds=45,
        request_timeout_seconds=90,
    )
    PluginMcpServer.objects.create(
        plugin=plugin,
        name="Alpha",
        slug="oauth",
        transport="streamable_http",
        url=services[1].oauth_server_url,
        auth_type="oauth",
        oauth_requirement_key="oauth",
        headers={"X-Example": plugin.slug},
    )
    for index, key in [(1, "oauth"), (0, "api_key")]:
        PluginCredentialRequirement.objects.create(
            plugin=plugin,
            key=key,
            credential_service=services[index],
            required=index == 0,
            description=f"Requirement for {plugin.slug}: {key}",
        )
    return plugin


def without_core_plugins(organization: Organization) -> None:
    """Switch the core plugins off, so snapshots hold only a test's plugins."""
    for plugin in Plugin.objects.filter(origin="core"):
        OrgPluginOptOut.objects.get_or_create(organization=organization, plugin=plugin)
