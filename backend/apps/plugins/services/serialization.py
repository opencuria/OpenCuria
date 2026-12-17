"""Plugin payloads for REST and MCP callers, built from loaded definitions."""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field

from apps.plugins.models import (
    SCOPE_BUILTIN,
    SCOPE_PERSONAL,
    Plugin,
    PluginCredentialRequirement,
    PluginMcpServer,
    PluginSkill,
)
from apps.plugins.schemas import (
    CredentialView,
    McpServerPayload,
    PluginPayload,
    RequirementPayload,
    SkillPayload,
)
from apps.plugins.services.icons import icon_url


@dataclass
class LoadedComponents:
    """A plugin's loaded skills, MCP servers and credential requirements."""

    skills: list[PluginSkill] = field(default_factory=list[PluginSkill])
    mcps: list[PluginMcpServer] = field(default_factory=list[PluginMcpServer])
    reqs: list[PluginCredentialRequirement] = field(
        default_factory=list[PluginCredentialRequirement]
    )


def _skill(skill: PluginSkill) -> SkillPayload:
    return SkillPayload(
        id=skill.id,
        name=skill.name,
        slug=skill.slug,
        description=skill.description,
        body=skill.body,
        position=skill.position,
    )


def _server(server: PluginMcpServer) -> McpServerPayload:
    return McpServerPayload(
        id=server.id,
        name=server.name,
        slug=server.slug,
        transport=server.transport,
        command=server.command,
        args=list(server.args or []),
        cwd=server.cwd,
        env=dict(server.env or {}),
        resources=dict(server.resources or {}),
        tool_policy=dict(server.tool_policy or {}),
        runtime_artifact=(
            dict(server.runtime_artifact) if server.runtime_artifact else None
        ),
        url=server.url,
        headers=dict(server.headers or {}),
        auth_type=server.auth_type,
        oauth_requirement_key=server.oauth_requirement_key,
    )


def _requirement(
    requirement: PluginCredentialRequirement, org_id: uuid.UUID | None
) -> RequirementPayload:
    service = requirement.credential_service
    return RequirementPayload(
        id=requirement.id,
        key=requirement.key,
        description=requirement.description,
        required=requirement.required,
        service_id=requirement.credential_service_id,
        service_name=service.name,
        service_slug=service.slug,
        credential_type=service.credential_type,
        **credential_view(requirement, org_id),
    )


def serialize_plugin(
    plugin: Plugin,
    components: LoadedComponents,
    *,
    org_enabled: bool,
    editable: bool = False,
    org_id: uuid.UUID | None = None,
) -> PluginPayload:
    """Serialize a fully loaded definition without further repository reads."""
    scope = plugin.scope
    return PluginPayload(
        id=plugin.id,
        name=plugin.name,
        slug=plugin.slug,
        description=plugin.description,
        origin=plugin.origin,
        scope=scope,
        icon_url=icon_url(plugin.icon.sha256) if plugin.icon else None,
        website_url=plugin.website_url,
        repository_url=plugin.repository_url,
        registry_name=plugin.registry_name,
        registry_version=plugin.registry_version,
        enabled=plugin.enabled,
        published=plugin.published,
        organization_id=plugin.organization_id,
        is_global=scope == SCOPE_BUILTIN,
        org_enabled=org_enabled,
        available=scope == SCOPE_PERSONAL
        or (org_enabled and plugin.enabled and plugin.published),
        editable=editable,
        skills=[_skill(skill) for skill in components.skills],
        mcp_servers=[_server(server) for server in components.mcps],
        credential_requirements=[
            _requirement(requirement, org_id) for requirement in components.reqs
        ],
        created_at=plugin.created_at,
        updated_at=plugin.updated_at,
    )


def credential_view(
    requirement: PluginCredentialRequirement, org_id: uuid.UUID | None
) -> CredentialView:
    """Return the plugin's own credential of a requirement, if usable here."""
    credential = requirement.credential
    if credential is None or credential.organization_id not in {None, org_id}:
        return CredentialView(
            credential_id=None, credential_name="", credential_scope=""
        )
    return CredentialView(
        credential_id=credential.id,
        credential_name=credential.name,
        credential_scope=(
            "personal" if credential.user_id is not None else "organization"
        ),
    )


def _blank_configuration(server: McpServerPayload) -> McpServerPayload:
    return McpServerPayload(
        id=server["id"],
        name=server["name"],
        slug=server["slug"],
        transport=server["transport"],
        command="",
        args=[],
        cwd="",
        env={},
        resources={},
        tool_policy={},
        runtime_artifact=None,
        url="",
        headers={},
        auth_type=server["auth_type"],
        oauth_requirement_key="",
    )


def member_view(payload: PluginPayload) -> PluginPayload:
    """Keep what members use a plugin for; blank its server configuration."""
    return {
        **payload,
        "mcp_servers": [
            _blank_configuration(server) for server in payload["mcp_servers"]
        ],
    }
