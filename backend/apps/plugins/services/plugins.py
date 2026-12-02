"""Plugin catalog: visibility, edit rights, create/update/delete and release."""

from __future__ import annotations

import uuid
from collections import defaultdict
from typing import Any

import structlog
from django.db import transaction

from apps.plugins.models import (
    SCOPE_ORGANIZATION,
    SCOPE_PERSONAL,
    Plugin,
    PluginCredentialRequirement,
    PluginMcpServer,
    PluginSkill,
)
from apps.plugins.repositories.plugins import (
    OrgPluginActivationRepository,
    PluginCredentialRequirementRepository,
    PluginMcpServerRepository,
    PluginRepository,
    PluginSkillRepository,
)
from apps.plugins.services.requirements import PluginRequirementService
from apps.plugins.services.serialization import member_view, serialize_plugin
from apps.plugins.services.validation import (
    assert_unique_slugs,
    normalize_mcp_payload,
    normalize_skill_payload,
    normalize_slug,
    validate_name,
    validate_no_oauth_placeholders,
    validate_oauth_requirements,
)
from common.exceptions import ConflictError, NotFoundError, ServiceError

logger = structlog.get_logger(__name__)


class PluginPermissionError(ServiceError):
    """The caller may see the plugin but not change it (HTTP 403)."""

    def __init__(self, message: str) -> None:
        super().__init__(message, code="forbidden")


class PluginService:
    """Business logic for plugins and their activations.

    Visibility: built-in plugins, the organization's plugins and the
    caller's own personal plugins. Built-in and organization plugins are
    *available* in workspaces once released for the organization (admin
    setting); personal plugins are always available to their owner.
    """

    def __init__(self) -> None:
        self.plugins = PluginRepository
        self.skills = PluginSkillRepository
        self.mcp_servers = PluginMcpServerRepository
        self.requirements = PluginCredentialRequirementRepository
        self.org_activations = OrgPluginActivationRepository
        self.requirement_links = PluginRequirementService()

    # -- Queries ------------------------------------------------------------

    def list_visible(
        self, *, org_id: uuid.UUID, user: Any = None, admin: bool = True
    ) -> list[dict]:
        """Return the plugins the caller sees, serialized for them.

        Members (``admin=False``) see built-in and organization plugins only
        once they are released for the organization, and none of the MCP
        server configuration admins maintain. Everyone sees their own
        personal plugins in full.
        """
        user_id = getattr(user, "id", None)
        plugins = list(self.plugins.list_visible(org_id, user_id))
        payloads = self._serialize_plugins(
            plugins, org_id=org_id, user_id=user_id, admin=admin
        )
        if admin:
            return payloads
        return [
            payload if payload["scope"] == SCOPE_PERSONAL else member_view(payload)
            for payload in payloads
            if payload["available"]
        ]

    def get_visible_model(
        self, plugin_id: uuid.UUID, *, org_id: uuid.UUID, user: Any = None
    ) -> Plugin:
        """Return a plugin the caller sees or raise NotFoundError."""
        plugin = self.plugins.get_visible_by_id(
            plugin_id, org_id, getattr(user, "id", None)
        )
        if plugin is None:
            raise NotFoundError("Plugin", str(plugin_id))
        return plugin

    def get_visible(
        self, plugin_id: uuid.UUID, *, org_id: uuid.UUID, user: Any, admin: bool
    ) -> dict:
        """Return one plugin serialized for the caller."""
        plugin = self.get_visible_model(plugin_id, org_id=org_id, user=user)
        payload = self._serialize_plugins(
            [plugin], org_id=org_id, user_id=getattr(user, "id", None), admin=admin
        )[0]
        if admin or payload["scope"] == SCOPE_PERSONAL:
            return payload
        if not payload["available"]:
            raise NotFoundError("Plugin", str(plugin_id))
        return member_view(payload)

    # -- Permissions ----------------------------------------------------------

    @staticmethod
    def can_edit(plugin: Plugin, *, user_id: int | None, admin: bool) -> bool:
        """Owners edit personal plugins, admins organization plugins."""
        if plugin.owner_id is not None:
            return user_id is not None and plugin.owner_id == user_id
        return plugin.organization_id is not None and admin

    def _editable_model(
        self, plugin_id: uuid.UUID, *, org_id: uuid.UUID, user: Any, admin: bool
    ) -> Plugin:
        plugin = self.get_visible_model(plugin_id, org_id=org_id, user=user)
        if (
            not admin
            and plugin.owner_id is None
            and not (
                plugin.enabled
                and plugin.published
                and plugin.id
                in self.org_activations.enabled_plugin_ids(
                    org_id, plugin_ids=[plugin.id]
                )
            )
        ):
            # Members never learn about shared plugins that are not released.
            raise NotFoundError("Plugin", str(plugin_id))
        if plugin.owner_id is None and plugin.organization_id is None:
            raise PluginPermissionError(
                "Built-in plugins cannot be changed; create a personal or "
                "organization plugin instead"
            )
        if not self.can_edit(plugin, user_id=getattr(user, "id", None), admin=admin):
            raise PluginPermissionError(
                "Only organization admins can change this plugin"
            )
        return plugin

    # -- Create / update / delete -------------------------------------------

    @transaction.atomic
    def create_plugin(
        self,
        *,
        org_id: uuid.UUID,
        user: Any,
        name: str,
        slug: str = "",
        scope: str = SCOPE_PERSONAL,
        admin: bool = False,
        description: str = "",
        enabled: bool = True,
        published: bool = True,
        skills: list[dict] | None = None,
        mcp_servers: list[dict] | None = None,
        credential_requirements: list[dict] | None = None,
    ) -> dict:
        """Create a personal or (admins only) organization plugin, atomically."""
        if scope not in {SCOPE_PERSONAL, SCOPE_ORGANIZATION}:
            raise ValueError("Plugin scope must be 'personal' or 'organization'")
        if scope == SCOPE_ORGANIZATION and not admin:
            raise PluginPermissionError(
                "Only organization admins can create organization plugins"
            )
        name = validate_name(name, field="Plugin name")
        normalized_slug = normalize_slug(slug or name, field="Plugin slug")
        taken = (
            self.plugins.get_personal_by_slug(normalized_slug, user.id)
            if scope == SCOPE_PERSONAL
            else self.plugins.get_org_by_slug(normalized_slug, org_id)
        )
        if taken:
            raise ConflictError(f"A plugin named '{name}' already exists")
        description = (description or "").strip()
        if len(description) > 10_000:
            raise ValueError("Plugin description is too long")

        normalized_skills = [
            normalize_skill_payload(dict(s), i) for i, s in enumerate(skills or [])
        ]
        assert_unique_slugs([s["slug"] for s in normalized_skills], "Skill")
        normalized_mcps = [normalize_mcp_payload(dict(m)) for m in (mcp_servers or [])]
        assert_unique_slugs([m["slug"] for m in normalized_mcps], "MCP server")

        # Validate + prepare credential requirements before writing anything.
        prepared_requirements = self.requirement_links.prepare(
            credential_requirements or [],
            org_id=org_id,
            user=user,
            scope=scope,
        )
        validate_oauth_requirements(
            normalized_mcps,
            prepared_requirements,
            organization_id=org_id,
        )
        validate_no_oauth_placeholders(normalized_mcps, prepared_requirements)

        plugin = self.plugins.create(
            name=name,
            slug=normalized_slug,
            description=description,
            organization_id=org_id if scope == SCOPE_ORGANIZATION else None,
            owner=user if scope == SCOPE_PERSONAL else None,
            created_by=user,
            enabled=bool(enabled),
            published=bool(published),
        )
        self.skills.replace_for_plugin(plugin, self._without_ids(normalized_skills))
        self.mcp_servers.replace_for_plugin(plugin, self._without_ids(normalized_mcps))
        self.requirement_links.store_values(
            plugin, prepared_requirements, org_id=org_id, user=user
        )
        self.requirement_links.create(plugin, prepared_requirements)
        logger.info("plugin_created", plugin_id=str(plugin.id), scope=scope)
        return self._serialize_plugins(
            [self.plugins.get_by_id(plugin.id)],
            org_id=org_id,
            user_id=user.id,
            admin=admin,
        )[0]

    @transaction.atomic
    def update_plugin(
        self,
        plugin_id: uuid.UUID,
        *,
        org_id: uuid.UUID,
        user: Any,
        admin: bool = False,
        name: str | None = None,
        slug: str | None = None,
        description: str | None = None,
        enabled: bool | None = None,
        published: bool | None = None,
        skills: list[dict] | None = None,
        mcp_servers: list[dict] | None = None,
        credential_requirements: list[dict] | None = None,
    ) -> dict:
        """Replace plugin metadata and full component lists, atomically.

        Owners change personal plugins, admins organization plugins;
        built-in plugins are read-only (403). Component lists that are sent
        replace the stored lists; omitted lists are kept.
        """
        plugin = self._editable_model(plugin_id, org_id=org_id, user=user, admin=admin)

        fields: dict = {}
        if name is not None:
            fields["name"] = validate_name(name, field="Plugin name")
        if slug is not None:
            # An empty slug means "derive from the (new) name": clients never
            # send user-editable slugs and ship `slug: ''` so renames
            # re-generate the slug. `None` (field omitted) keeps the stored
            # slug untouched for API clients.
            slug_source = slug.strip() or fields.get("name") or plugin.name
            normalized = normalize_slug(slug_source, field="Plugin slug")
            existing = (
                self.plugins.get_personal_by_slug(normalized, plugin.owner_id)
                if plugin.owner_id is not None
                else self.plugins.get_org_by_slug(normalized, plugin.organization_id)
            )
            if existing is not None and existing.id != plugin.id:
                raise ConflictError(
                    f"A plugin named '{fields.get('name', normalized)}' already exists"
                )
            fields["slug"] = normalized
        if description is not None:
            description = (description or "").strip()
            if len(description) > 10_000:
                raise ValueError("Plugin description is too long")
            fields["description"] = description
        if enabled is not None:
            fields["enabled"] = bool(enabled)
        if published is not None:
            fields["published"] = bool(published)
        if fields:
            self.plugins.update(plugin, **fields)
            plugin = self.plugins.get_by_id(plugin.id)

        # Validate replacement lists before mutating stored components.
        normalized_skills = normalized_mcps = None
        if skills is not None:
            normalized_skills = [
                normalize_skill_payload(dict(s), i) for i, s in enumerate(skills)
            ]
            assert_unique_slugs([s["slug"] for s in normalized_skills], "Skill")
        stored_servers = self.mcp_servers.list_existing(plugin.id)
        if mcp_servers is not None:
            normalized_mcps = [normalize_mcp_payload(dict(m)) for m in mcp_servers]
            assert_unique_slugs([m["slug"] for m in normalized_mcps], "MCP server")
        prepared_requirements = None
        if credential_requirements is not None:
            prepared_requirements = self.requirement_links.prepare(
                credential_requirements,
                org_id=org_id,
                user=user,
                scope=plugin.scope,
            )
        effective_mcps = (
            normalized_mcps
            if normalized_mcps is not None
            else [
                normalize_mcp_payload(
                    {
                        "name": m.name,
                        "slug": m.slug,
                        "transport": m.transport,
                        "command": m.command,
                        "args": m.args,
                        "cwd": m.cwd,
                        "env": m.env,
                        "resources": m.resources,
                        "tool_policy": m.tool_policy,
                        "runtime_artifact": m.runtime_artifact or None,
                        "url": m.url,
                        "headers": m.headers,
                        "auth_type": m.auth_type,
                        "oauth_requirement_key": m.oauth_requirement_key,
                        "startup_timeout_seconds": m.startup_timeout_seconds,
                        "request_timeout_seconds": m.request_timeout_seconds,
                    }
                )
                for m in stored_servers
            ]
        )
        effective_reqs = (
            prepared_requirements
            if prepared_requirements is not None
            else [
                {"key": r.key, "service": r.credential_service}
                for r in self.requirements.list_for_plugin(plugin.id)
            ]
        )
        validate_oauth_requirements(
            effective_mcps,
            effective_reqs,
            organization_id=org_id,
        )
        validate_no_oauth_placeholders(effective_mcps, effective_reqs)

        if normalized_skills is not None:
            self.skills.replace_for_plugin(plugin, normalized_skills)
        if normalized_mcps is not None:
            self.mcp_servers.replace_for_plugin(plugin, normalized_mcps)
        if prepared_requirements is not None:
            self.requirement_links.store_values(
                plugin, prepared_requirements, org_id=org_id, user=user
            )
            self.requirement_links.replace(plugin, prepared_requirements)
        # Touch the plugin so running agents notice changed components.
        self.plugins.update(plugin)

        logger.info("plugin_updated", plugin_id=str(plugin.id))
        return self._serialize_plugins(
            [self.plugins.get_by_id(plugin.id)],
            org_id=org_id,
            user_id=getattr(user, "id", None),
            admin=admin,
        )[0]

    @transaction.atomic
    def delete_plugin(
        self, plugin_id: uuid.UUID, *, org_id: uuid.UUID, user: Any, admin: bool
    ) -> Plugin:
        """Delete a personal or organization plugin; credentials are kept."""
        plugin = self._editable_model(plugin_id, org_id=org_id, user=user, admin=admin)
        self.requirements.delete_for_plugin(plugin.id)
        self.plugins.delete(plugin.id)
        logger.info("plugin_deleted", plugin_id=str(plugin_id))
        return plugin

    # -- Org activation ------------------------------------------------------

    def set_org_activation(
        self,
        plugin_id: uuid.UUID,
        *,
        org_id: uuid.UUID,
        user,
        active: bool,
    ) -> dict:
        """Release or withdraw a built-in/organization plugin org-wide.

        Workspace selections are kept. Activation requires an enabled and
        published definition (409 ``plugin_not_available`` otherwise);
        deactivation always succeeds. Personal plugins need no release.
        """
        plugin = self.get_visible_model(plugin_id, org_id=org_id, user=user)
        if plugin.owner_id is not None:
            raise ConflictError(
                "Personal plugins are always available to their owner and are "
                "not released for the organization",
                code="personal_plugin",
            )
        if active and not (plugin.enabled and plugin.published):
            raise ConflictError(
                f"Plugin '{plugin.slug}' is not available for activation "
                "(it is disabled or unpublished)",
                code="plugin_not_available",
            )
        self.org_activations.set_enabled(
            org_id=org_id, plugin=plugin, enabled_by=user, active=bool(active)
        )
        return self._serialize_plugins(
            [self.plugins.get_by_id(plugin.id)],
            org_id=org_id,
            user_id=getattr(user, "id", None),
            admin=True,
        )[0]

    # -- Internal helpers ----------------------------------------------------

    @staticmethod
    def _without_ids(items: list[dict]) -> list[dict]:
        """New plugins never adopt component IDs a client sent."""
        return [{**item, "id": None} for item in items]

    def _serialize_plugins(
        self,
        plugins: list[Plugin],
        *,
        org_id: uuid.UUID,
        user_id: int | None = None,
        admin: bool = True,
    ) -> list[dict]:
        """Load components once for the requested definitions, preserving order."""
        if not plugins:
            return []
        plugin_ids = [plugin.id for plugin in plugins]
        skills: dict[uuid.UUID, list[PluginSkill]] = defaultdict(list)
        mcps: dict[uuid.UUID, list[PluginMcpServer]] = defaultdict(list)
        reqs: dict[uuid.UUID, list[PluginCredentialRequirement]] = defaultdict(list)
        for skill in self.skills.list_for_plugins(plugin_ids):
            skills[skill.plugin_id].append(skill)
        for server in self.mcp_servers.list_for_plugins(plugin_ids):
            mcps[server.plugin_id].append(server)
        for requirement in self.requirements.list_for_plugins(plugin_ids):
            reqs[requirement.plugin_id].append(requirement)
        enabled_ids = self.org_activations.enabled_plugin_ids(
            org_id, plugin_ids=plugin_ids
        )
        return [
            serialize_plugin(
                plugin,
                skills=skills[plugin.id],
                mcps=mcps[plugin.id],
                reqs=reqs[plugin.id],
                org_enabled=plugin.id in enabled_ids,
                editable=self.can_edit(plugin, user_id=user_id, admin=admin),
                org_id=org_id,
            )
            for plugin in plugins
        ]
