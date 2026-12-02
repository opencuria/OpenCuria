"""Plugin payloads for REST and MCP callers, built from loaded definitions."""

from __future__ import annotations

import uuid

from apps.plugins.models import (
    SCOPE_BUILTIN,
    SCOPE_PERSONAL,
    Plugin,
    PluginCredentialRequirement,
    PluginMcpServer,
    PluginSkill,
)


def serialize_plugin(
    plugin: Plugin,
    *,
    skills: list[PluginSkill],
    mcps: list[PluginMcpServer],
    reqs: list[PluginCredentialRequirement],
    org_enabled: bool,
    editable: bool = False,
    org_id: uuid.UUID | None = None,
) -> dict:
    """Serialize a fully loaded definition without further repository reads."""
    scope = plugin.scope
    return {
        "id": plugin.id,
        "name": plugin.name,
        "slug": plugin.slug,
        "description": plugin.description,
        "scope": scope,
        "enabled": plugin.enabled,
        "published": plugin.published,
        "organization_id": plugin.organization_id,
        "is_global": scope == SCOPE_BUILTIN,
        "org_enabled": org_enabled,
        "available": scope == SCOPE_PERSONAL
        or (org_enabled and plugin.enabled and plugin.published),
        "editable": editable,
        "skills": [
            {
                "id": s.id,
                "name": s.name,
                "slug": s.slug,
                "description": s.description,
                "body": s.body,
                "position": s.position,
            }
            for s in skills
        ],
        "mcp_servers": [
            {
                "id": m.id,
                "name": m.name,
                "slug": m.slug,
                "transport": m.transport,
                "command": m.command,
                "args": list(m.args or []),
                "cwd": m.cwd,
                "env": dict(m.env or {}),
                "resources": dict(m.resources or {}),
                "tool_policy": dict(m.tool_policy or {}),
                "runtime_artifact": dict(m.runtime_artifact)
                if m.runtime_artifact
                else None,
                "url": m.url,
                "headers": dict(m.headers or {}),
                "auth_type": m.auth_type,
                "oauth_requirement_key": m.oauth_requirement_key,
            }
            for m in mcps
        ],
        "credential_requirements": [
            {
                "id": r.id,
                "key": r.key,
                "description": r.description,
                "required": r.required,
                "service_id": r.credential_service_id,
                "service_name": r.credential_service.name,
                "service_slug": r.credential_service.slug,
                "credential_type": r.credential_service.credential_type,
                **credential_view(r, org_id),
            }
            for r in reqs
        ],
        "created_at": plugin.created_at,
        "updated_at": plugin.updated_at,
    }


def credential_view(
    requirement: PluginCredentialRequirement, org_id: uuid.UUID | None
) -> dict:
    """The plugin's own credential of a requirement, if usable here."""
    credential = requirement.credential
    if credential is None or credential.organization_id not in {None, org_id}:
        return {
            "credential_id": None,
            "credential_name": "",
            "credential_scope": "",
        }
    return {
        "credential_id": credential.id,
        "credential_name": credential.name,
        "credential_scope": (
            "personal" if credential.user_id is not None else "organization"
        ),
    }


def member_view(payload: dict) -> dict:
    """Keep what members use a plugin for; blank its server configuration."""
    return {
        **payload,
        "mcp_servers": [
            {
                **server,
                "command": "",
                "args": [],
                "cwd": "",
                "env": {},
                "resources": {},
                "tool_policy": {},
                "runtime_artifact": None,
                "url": "",
                "headers": {},
                "oauth_requirement_key": "",
            }
            for server in payload["mcp_servers"]
        ],
    }
