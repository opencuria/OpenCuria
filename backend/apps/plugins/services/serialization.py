"""Plugin components loaded once per kind, and payloads for REST and MCP callers."""

from __future__ import annotations

import uuid
from collections import defaultdict
from dataclasses import dataclass, field

from apps.plugins.models import (
    SCOPE_BUILTIN,
    SCOPE_PERSONAL,
    Plugin,
    PluginCredentialRequirement,
    PluginMcpServer,
    PluginSetting,
    PluginSkill,
)
from apps.plugins.repositories.plugin_settings import PluginSettingRepository
from apps.plugins.repositories.plugins import (
    PluginCredentialRequirementRepository,
    PluginMcpServerRepository,
    PluginSkillRepository,
)
from apps.plugins.repositories.skill_files import PluginSkillFileRepository, StoredFile
from apps.plugins.schemas import (
    CredentialView,
    McpServerPayload,
    PluginPayload,
    RequirementPayload,
    SettingPayload,
    SkillFilePayload,
    SkillPayload,
)
from apps.plugins.services.icons import icon_url
from apps.plugins.services.setting_values import SettingSpec


@dataclass
class LoadedComponents:
    """A plugin's loaded skills (with files), MCP servers, requirements, settings."""

    skills: list[PluginSkill] = field(default_factory=list[PluginSkill])
    mcps: list[PluginMcpServer] = field(default_factory=list[PluginMcpServer])
    reqs: list[PluginCredentialRequirement] = field(
        default_factory=list[PluginCredentialRequirement]
    )
    settings: list[PluginSetting] = field(default_factory=list[PluginSetting])
    #: Supporting files by skill id.
    files: dict[uuid.UUID, list[StoredFile]] = field(
        default_factory=dict[uuid.UUID, list[StoredFile]]
    )


def load_components(
    plugin_ids: list[uuid.UUID],
) -> defaultdict[uuid.UUID, LoadedComponents]:
    """Load skills (with their files), servers, requirements and settings once."""
    loaded: defaultdict[uuid.UUID, LoadedComponents] = defaultdict(LoadedComponents)
    if not plugin_ids:
        return loaded
    for skill in PluginSkillRepository.list_for_plugins(plugin_ids):
        loaded[skill.plugin_id].skills.append(skill)
    skill_plugins = {
        skill.id: plugin_id
        for plugin_id, components in loaded.items()
        for skill in components.skills
    }
    for stored in PluginSkillFileRepository.list_for_skills(list(skill_plugins)):
        loaded[skill_plugins[stored.skill_id]].files.setdefault(
            stored.skill_id, []
        ).append(stored)
    for server in PluginMcpServerRepository.list_for_plugins(plugin_ids):
        loaded[server.plugin_id].mcps.append(server)
    for requirement in PluginCredentialRequirementRepository.list_for_plugins(
        plugin_ids
    ):
        loaded[requirement.plugin_id].reqs.append(requirement)
    for setting in PluginSettingRepository.list_for_plugins(plugin_ids):
        loaded[setting.plugin_id].settings.append(setting)
    return loaded


def setting_specs(components: LoadedComponents) -> list[SettingSpec]:
    """Return the value rules of a plugin's loaded settings."""
    return [
        SettingSpec(
            key=setting.key,
            label=setting.label,
            type=setting.type,
            required=setting.required,
            default=setting.default,
            options=tuple(setting.options or []),
        )
        for setting in components.settings
    ]


def _skill(skill: PluginSkill, files: list[StoredFile]) -> SkillPayload:
    return SkillPayload(
        id=skill.id,
        name=skill.name,
        slug=skill.slug,
        description=skill.description,
        body=skill.body,
        position=skill.position,
        license=skill.license,
        compatibility=skill.compatibility,
        metadata=dict(skill.metadata or {}),
        allowed_tools=skill.allowed_tools,
        source_url=skill.source_url,
        files=[
            SkillFilePayload(
                path=stored.path,
                sha256=stored.sha256,
                size=stored.size,
                executable=stored.executable,
            )
            for stored in files
        ],
    )


def setting_payload(setting: PluginSetting) -> SettingPayload:
    """Serialize one setting definition."""
    return SettingPayload(
        key=setting.key,
        label=setting.label,
        description=setting.description,
        type=setting.type,
        required=setting.required,
        default=setting.default,
        options=list(setting.options or []),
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
        category=plugin.category,
        enabled=plugin.enabled,
        published=plugin.published,
        organization_id=plugin.organization_id,
        is_global=scope == SCOPE_BUILTIN,
        org_enabled=org_enabled,
        available=scope == SCOPE_PERSONAL
        or (org_enabled and plugin.enabled and plugin.published),
        editable=editable,
        skills=[
            _skill(skill, components.files.get(skill.id, []))
            for skill in components.skills
        ],
        mcp_servers=[_server(server) for server in components.mcps],
        credential_requirements=[
            _requirement(requirement, org_id) for requirement in components.reqs
        ],
        settings=[setting_payload(setting) for setting in components.settings],
        has_setup=bool(
            plugin.setup_script_linux.strip() or plugin.setup_script_windows.strip()
        ),
        setup_script_linux=plugin.setup_script_linux,
        setup_script_windows=plugin.setup_script_windows,
        setup_timeout_seconds=plugin.setup_timeout_seconds,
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
    """Keep what members use a plugin for; blank its server and setup scripts."""
    return {
        **payload,
        "mcp_servers": [
            _blank_configuration(server) for server in payload["mcp_servers"]
        ],
        "setup_script_linux": "",
        "setup_script_windows": "",
    }
