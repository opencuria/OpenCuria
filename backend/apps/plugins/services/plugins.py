"""Plugins: visibility, edit rights, create/update/delete, release and opt-out."""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from dataclasses import dataclass, field

import structlog
from django.db import transaction

from apps.accounts.models import User
from apps.plugins.enums import (
    DEFAULT_SETUP_TIMEOUT_SECONDS,
)
from apps.plugins.models import (
    SCOPE_ORGANIZATION,
    SCOPE_PERSONAL,
    Plugin,
    PluginMcpServer,
)
from apps.plugins.repositories.icons import PluginIconRepository
from apps.plugins.repositories.plugin_settings import PluginSettingRepository
from apps.plugins.repositories.plugins import (
    NewPlugin,
    OrgPluginActivationRepository,
    OrgPluginOptOutRepository,
    PluginCredentialRequirementRepository,
    PluginFields,
    PluginMcpServerRepository,
    PluginRepository,
    PluginSkillRepository,
)
from apps.plugins.repositories.setups import WorkspacePluginSetupRepository
from apps.plugins.schemas import CorePluginOut, PluginPayload
from apps.plugins.services.plugin_parts import (
    PluginSetup,
    check_setting_references,
    check_skill_files,
    plugin_category,
    plugin_settings,
    prune_skill_blobs,
    setup_fields,
    stored_settings,
    write_skill_files,
)
from apps.plugins.services.requirements import (
    PluginRequirementService,
    PreparedRequirement,
)
from apps.plugins.services.serialization import (
    load_components,
    member_view,
    serialize_plugin,
)
from apps.plugins.services.setting_values import (
    SettingFields,
)
from apps.plugins.services.validation import (
    McpServerValues,
    Payload,
    RequirementLink,
    SkillValues,
    assert_unique_slugs,
    is_payload,
    normalize_mcp_payload,
    normalize_skill_payload,
    normalize_slug,
    validate_name,
    validate_no_oauth_placeholders,
    validate_oauth_requirements,
)
from common.exceptions import ConflictError, NotFoundError, ServiceError

logger = structlog.get_logger(__name__)

#: The longest plugin description.
MAX_DESCRIPTION_LENGTH = 10_000


class PluginPermissionError(ServiceError):
    """The caller may see the plugin but not change it (HTTP 403)."""

    def __init__(self, message: str) -> None:
        super().__init__(message, code="forbidden")


@dataclass(frozen=True)
class PluginEditor:
    """Who changes plugins: a member, their organization and admin role."""

    org_id: uuid.UUID
    user: User
    admin: bool = False


@dataclass(frozen=True)
class PluginComponents:
    """Component lists as callers send them; None keeps a stored list."""

    skills: Sequence[object] | None = None
    mcp_servers: Sequence[object] | None = None
    credential_requirements: Sequence[object] | None = None
    settings: Sequence[object] | None = None


@dataclass(frozen=True)
class PluginSource:
    """Where a plugin came from: its icon, links and MCP Registry entry.

    ``icon`` is the hash of a stored icon (the registry import stores it);
    None keeps the stored value on updates, an empty string removes it.
    """

    icon: str | None = None
    registry_name: str | None = None
    registry_version: str | None = None
    website_url: str | None = None
    repository_url: str | None = None


@dataclass(frozen=True)
class PluginDraft:
    """A new plugin's metadata."""

    name: str
    slug: str = ""
    scope: str = SCOPE_PERSONAL
    description: str = ""
    enabled: bool = True
    published: bool = True
    category: str = ""
    source: PluginSource = field(default_factory=PluginSource)
    setup: PluginSetup = field(default_factory=PluginSetup)


@dataclass(frozen=True)
class PluginChanges:
    """Metadata changes of a plugin; None keeps a field.

    An empty ``slug`` derives the slug from the (new) name.
    """

    name: str | None = None
    slug: str | None = None
    description: str | None = None
    enabled: bool | None = None
    published: bool | None = None
    category: str | None = None
    source: PluginSource = field(default_factory=PluginSource)
    setup: PluginSetup = field(default_factory=PluginSetup)


@dataclass
class _Validated:
    """Normalized replacement lists; None keeps a stored list."""

    skills: list[SkillValues] | None = None
    mcps: list[McpServerValues] | None = None
    requirements: list[PreparedRequirement] | None = None
    settings: list[SettingFields] | None = None
    stored_servers: list[PluginMcpServer] = field(default_factory=list[PluginMcpServer])


def _description(value: str) -> str:
    description = (value or "").strip()
    if len(description) > MAX_DESCRIPTION_LENGTH:
        raise ValueError("Plugin description is too long")
    return description


def _link(value: str, field_name: str) -> str:
    """Return an HTTPS link (or nothing) shown with the plugin."""
    link = (value or "").strip()
    if link and (not link.startswith("https://") or len(link) > 2048):
        raise ValueError(f"{field_name} must be an HTTPS URL")
    return link


def _icon_id(icon: str) -> uuid.UUID | None:
    """Return the stored icon a hash names (empty: no icon)."""
    if not icon:
        return None
    stored = PluginIconRepository.get(icon)
    if stored is None:
        raise ValueError("Unknown icon; import it from the MCP Registry again")
    return stored.id


def _source_fields(source: PluginSource) -> PluginFields:
    """Validate where a plugin came from into the fields to write."""
    fields = PluginFields()
    if source.icon is not None:
        fields["icon_id"] = _icon_id(source.icon)
    if source.registry_name is not None:
        fields["registry_name"] = source.registry_name.strip()[:255]
    if source.registry_version is not None:
        fields["registry_version"] = source.registry_version.strip()[:64]
    if source.website_url is not None:
        fields["website_url"] = _link(source.website_url, "Website URL")
    if source.repository_url is not None:
        fields["repository_url"] = _link(source.repository_url, "Repository URL")
    return fields


def _mappings(items: Sequence[object] | None) -> list[Payload]:
    """Return the component entries that are JSON objects (others are empty)."""
    return [item if is_payload(item) else {} for item in items or []]


def _skills(items: Sequence[object]) -> list[SkillValues]:
    skills = [normalize_skill_payload(s, i) for i, s in enumerate(_mappings(items))]
    assert_unique_slugs([s["slug"] for s in skills], "Skill")
    return skills


def _mcps(items: Sequence[object]) -> list[McpServerValues]:
    mcps = [normalize_mcp_payload(m) for m in _mappings(items)]
    assert_unique_slugs([m["slug"] for m in mcps], "MCP server")
    return mcps


def _stored_mcp(server: PluginMcpServer) -> McpServerValues:
    """Re-validate a stored MCP server like a submitted one."""
    return normalize_mcp_payload(
        {
            "name": server.name,
            "slug": server.slug,
            "transport": server.transport,
            "command": server.command,
            "args": server.args,
            "cwd": server.cwd,
            "env": server.env,
            "resources": server.resources,
            "tool_policy": server.tool_policy,
            "runtime_artifact": server.runtime_artifact or None,
            "url": server.url,
            "headers": server.headers,
            "auth_type": server.auth_type,
            "oauth_requirement_key": server.oauth_requirement_key,
            "startup_timeout_seconds": server.startup_timeout_seconds,
            "request_timeout_seconds": server.request_timeout_seconds,
        }
    )


class PluginService:
    """Business logic for plugins and their activations.

    Visibility: catalog plugins, the organization's plugins and the
    caller's own personal plugins. Catalog and organization plugins are
    *available* in workspaces once released for the organization (admin
    setting); personal plugins are always available to their owner. Core
    plugins are in no list: they are on unless an admin switches them off.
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
        self, *, org_id: uuid.UUID, user: User | None = None, admin: bool = True
    ) -> list[PluginPayload]:
        """Return the plugins the caller sees, serialized for them.

        Members (``admin=False``) see catalog and organization plugins only
        once they are released for the organization, and none of the MCP
        server configuration admins maintain. Everyone sees their own
        personal plugins in full.
        """
        user_id = None if user is None else user.id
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
        self, plugin_id: uuid.UUID, *, org_id: uuid.UUID, user: User | None = None
    ) -> Plugin:
        """Return a plugin the caller sees or raise NotFoundError."""
        plugin = self.plugins.get_visible_by_id(
            plugin_id, org_id, None if user is None else user.id
        )
        if plugin is None:
            raise NotFoundError("Plugin", str(plugin_id))
        return plugin

    def get_visible(
        self, plugin_id: uuid.UUID, *, org_id: uuid.UUID, user: User, admin: bool
    ) -> PluginPayload:
        """Return one plugin serialized for the caller."""
        plugin = self.get_visible_model(plugin_id, org_id=org_id, user=user)
        payload = self._serialize_plugins(
            [plugin], org_id=org_id, user_id=user.id, admin=admin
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

    def _released(self, plugin: Plugin, org_id: uuid.UUID) -> bool:
        """Whether a shared plugin is available to the organization's members."""
        return (
            plugin.enabled
            and plugin.published
            and plugin.id
            in self.org_activations.enabled_plugin_ids(org_id, plugin_ids=[plugin.id])
        )

    def _editable_model(self, plugin_id: uuid.UUID, editor: PluginEditor) -> Plugin:
        plugin = self.get_visible_model(
            plugin_id, org_id=editor.org_id, user=editor.user
        )
        if (
            not editor.admin
            and plugin.owner_id is None
            and not self._released(plugin, editor.org_id)
        ):
            # Members never learn about shared plugins that are not released.
            raise NotFoundError("Plugin", str(plugin_id))
        if plugin.owner_id is None and plugin.organization_id is None:
            raise PluginPermissionError(
                "Integrations OpenCuria ships cannot be changed; create a personal or "
                "organization plugin instead"
            )
        if not self.can_edit(plugin, user_id=editor.user.id, admin=editor.admin):
            raise PluginPermissionError(
                "Only organization admins can change this plugin"
            )
        return plugin

    # -- Create / update / delete -------------------------------------------

    def _slug_taken(
        self,
        slug: str,
        *,
        owner_id: int | None,
        organization_id: uuid.UUID | None,
    ) -> Plugin | None:
        """Return the plugin of the same scope that already uses *slug*."""
        if owner_id is not None:
            return self.plugins.get_personal_by_slug(slug, owner_id)
        if organization_id is None:
            return None
        return self.plugins.get_org_by_slug(slug, organization_id)

    @transaction.atomic
    def create_plugin(
        self,
        editor: PluginEditor,
        draft: PluginDraft,
        components: PluginComponents | None = None,
    ) -> PluginPayload:
        """Create a personal or (admins only) organization plugin, atomically."""
        components = components or PluginComponents()
        if draft.scope not in {SCOPE_PERSONAL, SCOPE_ORGANIZATION}:
            raise ValueError("Plugin scope must be 'personal' or 'organization'")
        if draft.scope == SCOPE_ORGANIZATION and not editor.admin:
            raise PluginPermissionError(
                "Only organization admins can create organization plugins"
            )
        personal = draft.scope == SCOPE_PERSONAL
        name = validate_name(draft.name, field="Plugin name")
        slug = normalize_slug(draft.slug or name, field="Plugin slug")
        if self._slug_taken(
            slug,
            owner_id=editor.user.id if personal else None,
            organization_id=None if personal else editor.org_id,
        ):
            raise ConflictError(f"A plugin named '{name}' already exists")
        description = _description(draft.description)
        category = plugin_category(draft.category)
        setup = setup_fields(draft.setup)
        skills = _skills(components.skills or [])
        check_skill_files(skills)
        mcps = _mcps(components.mcp_servers or [])
        settings = plugin_settings(components.settings or [])
        check_setting_references(mcps, settings)
        # Validate + prepare credential requirements before writing anything.
        requirements = self.requirement_links.prepare(
            components.credential_requirements or [],
            org_id=editor.org_id,
            user=editor.user,
            scope=draft.scope,
        )
        validate_oauth_requirements(mcps, requirements, organization_id=editor.org_id)
        validate_no_oauth_placeholders(mcps, requirements)
        source = _source_fields(draft.source)
        plugin = self.plugins.create(
            NewPlugin(
                name=name,
                slug=slug,
                description=description,
                organization_id=None if personal else editor.org_id,
                owner=editor.user if personal else None,
                created_by=editor.user,
                enabled=bool(draft.enabled),
                published=bool(draft.published),
                registry_name=source.get("registry_name", ""),
                registry_version=source.get("registry_version", ""),
                website_url=source.get("website_url", ""),
                repository_url=source.get("repository_url", ""),
                icon_id=source.get("icon_id"),
                category=category,
                setup_script_linux=setup.get("setup_script_linux", ""),
                setup_script_windows=setup.get("setup_script_windows", ""),
                setup_timeout_seconds=setup.get(
                    "setup_timeout_seconds", DEFAULT_SETUP_TIMEOUT_SECONDS
                ),
            )
        )
        # New plugins never adopt component IDs a client sent.
        stored = self.skills.replace_for_plugin(
            plugin, [{**s, "id": None} for s in skills]
        )
        write_skill_files(stored, skills)
        self.mcp_servers.replace_for_plugin(plugin, [{**m, "id": None} for m in mcps])
        PluginSettingRepository.replace_for_plugin(plugin, settings)
        self.requirement_links.store_values(
            plugin, requirements, org_id=editor.org_id, user=editor.user
        )
        self.requirement_links.create(plugin, requirements)
        logger.info("plugin_created", plugin_id=str(plugin.id), scope=draft.scope)
        return self._serialized(plugin.id, editor)

    def _metadata_fields(self, plugin: Plugin, changes: PluginChanges) -> PluginFields:
        """Validate metadata changes into the fields to write."""
        fields = PluginFields()
        if changes.name is not None:
            fields["name"] = validate_name(changes.name, field="Plugin name")
        if changes.slug is not None:
            fields["slug"] = self._renamed_slug(plugin, changes.slug, fields)
        if changes.description is not None:
            fields["description"] = _description(changes.description)
        if changes.enabled is not None:
            fields["enabled"] = bool(changes.enabled)
        if changes.published is not None:
            fields["published"] = bool(changes.published)
        if changes.category is not None:
            fields["category"] = plugin_category(changes.category)
        fields.update(_source_fields(changes.source))
        fields.update(setup_fields(changes.setup))
        return fields

    def _renamed_slug(self, plugin: Plugin, slug: str, fields: PluginFields) -> str:
        # An empty slug means "derive from the (new) name": clients never
        # send user-editable slugs and ship `slug: ''` so renames
        # re-generate the slug. `None` (field omitted) keeps the stored
        # slug untouched for API clients.
        source = slug.strip() or fields.get("name") or plugin.name
        normalized = normalize_slug(source, field="Plugin slug")
        existing = self._slug_taken(
            normalized,
            owner_id=plugin.owner_id,
            organization_id=plugin.organization_id,
        )
        if existing is not None and existing.id != plugin.id:
            raise ConflictError(
                f"A plugin named '{fields.get('name', normalized)}' already exists"
            )
        return normalized

    def _validated_components(
        self, plugin: Plugin, editor: PluginEditor, components: PluginComponents
    ) -> _Validated:
        """Validate replacement lists against the components that stay."""
        validated = _Validated(stored_servers=self.mcp_servers.list_existing(plugin.id))
        if components.skills is not None:
            validated.skills = _skills(components.skills)
            check_skill_files(validated.skills)
        if components.mcp_servers is not None:
            validated.mcps = _mcps(components.mcp_servers)
        if components.settings is not None:
            validated.settings = plugin_settings(components.settings)
        if components.credential_requirements is not None:
            validated.requirements = self.requirement_links.prepare(
                components.credential_requirements,
                org_id=editor.org_id,
                user=editor.user,
                scope=plugin.scope,
            )
        effective_mcps = (
            validated.mcps
            if validated.mcps is not None
            else [_stored_mcp(m) for m in validated.stored_servers]
        )
        effective_reqs: Sequence[RequirementLink] = (
            validated.requirements
            if validated.requirements is not None
            else [
                RequirementLink(key=r.key, service=r.credential_service)
                for r in self.requirements.list_for_plugin(plugin.id)
            ]
        )
        validate_oauth_requirements(
            effective_mcps, effective_reqs, organization_id=editor.org_id
        )
        validate_no_oauth_placeholders(effective_mcps, effective_reqs)
        effective_settings = (
            validated.settings
            if validated.settings is not None
            else stored_settings(plugin.id)
        )
        check_setting_references(effective_mcps, effective_settings)
        return validated

    @transaction.atomic
    def update_plugin(
        self,
        plugin_id: uuid.UUID,
        editor: PluginEditor,
        changes: PluginChanges | None = None,
        components: PluginComponents | None = None,
    ) -> PluginPayload:
        """Replace plugin metadata and full component lists, atomically.

        Owners change personal plugins, admins organization plugins;
        catalog integrations are read-only (403). Component lists that are sent
        replace the stored lists; omitted lists are kept.
        """
        plugin = self._editable_model(plugin_id, editor)
        scripts = (plugin.setup_script_linux, plugin.setup_script_windows)
        fields = self._metadata_fields(plugin, changes or PluginChanges())
        if fields:
            self.plugins.update(plugin, **fields)
            plugin = self._reloaded(plugin.id)
        # Validate replacement lists before mutating stored components.
        validated = self._validated_components(
            plugin, editor, components or PluginComponents()
        )
        if validated.skills is not None:
            stored = self.skills.replace_for_plugin(plugin, validated.skills)
            write_skill_files(stored, validated.skills)
        if validated.mcps is not None:
            self.mcp_servers.replace_for_plugin(plugin, validated.mcps)
        if validated.settings is not None:
            PluginSettingRepository.replace_for_plugin(plugin, validated.settings)
        if scripts != (plugin.setup_script_linux, plugin.setup_script_windows):
            # A new setup version runs again wherever the plugin is set up.
            WorkspacePluginSetupRepository.request_again(plugin.id)
        if validated.requirements is not None:
            self.requirement_links.store_values(
                plugin, validated.requirements, org_id=editor.org_id, user=editor.user
            )
            self.requirement_links.replace(plugin, validated.requirements)
        # Touch the plugin so running agents notice changed components.
        self.plugins.update(plugin)
        logger.info("plugin_updated", plugin_id=str(plugin.id))
        return self._serialized(plugin.id, editor)

    @transaction.atomic
    def delete_plugin(
        self, plugin_id: uuid.UUID, *, org_id: uuid.UUID, user: User, admin: bool
    ) -> Plugin:
        """Delete a personal or organization plugin; credentials are kept."""
        plugin = self._editable_model(plugin_id, PluginEditor(org_id, user, admin))
        self.requirements.delete_for_plugin(plugin.id)
        self.plugins.delete(plugin.id)
        prune_skill_blobs()
        logger.info("plugin_deleted", plugin_id=str(plugin_id))
        return plugin

    # -- Org activation ------------------------------------------------------

    def set_org_activation(
        self,
        plugin_id: uuid.UUID,
        *,
        org_id: uuid.UUID,
        user: User,
        active: bool,
    ) -> PluginPayload:
        """Release or withdraw a catalog or organization plugin org-wide.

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
        return self._serialized(plugin.id, PluginEditor(org_id, user, admin=True))

    # -- Core capabilities ---------------------------------------------------

    def list_core(self, *, org_id: uuid.UUID) -> list[CorePluginOut]:
        """Return the core plugins and whether the organization keeps them on."""
        opted_out = OrgPluginOptOutRepository.plugin_ids(org_id)
        return [
            CorePluginOut(
                id=plugin.id,
                name=plugin.name,
                description=plugin.description,
                enabled=plugin.id not in opted_out,
            )
            for plugin in self.plugins.list_core()
        ]

    def set_core_enabled(
        self, plugin_id: uuid.UUID, *, org_id: uuid.UUID, user: User, enabled: bool
    ) -> CorePluginOut:
        """Switch a core plugin on or off for every workspace of the organization.

        The caller checks the admin role.
        """
        plugin = self.plugins.get_core(plugin_id)
        if plugin is None:
            raise NotFoundError("Core capability", str(plugin_id))
        OrgPluginOptOutRepository.set_opted_out(
            org_id=org_id, plugin=plugin, user=user, opted_out=not enabled
        )
        logger.info(
            "core_plugin_switched",
            plugin_id=str(plugin.id),
            organization_id=str(org_id),
            enabled=enabled,
        )
        return CorePluginOut(
            id=plugin.id,
            name=plugin.name,
            description=plugin.description,
            enabled=enabled,
        )

    # -- Internal helpers ----------------------------------------------------

    def _reloaded(self, plugin_id: uuid.UUID) -> Plugin:
        plugin = self.plugins.get_by_id(plugin_id)
        if plugin is None:
            raise NotFoundError("Plugin", str(plugin_id))
        return plugin

    def _serialized(self, plugin_id: uuid.UUID, editor: PluginEditor) -> PluginPayload:
        """Serialize a just-written plugin for its editor."""
        return self._serialize_plugins(
            [self._reloaded(plugin_id)],
            org_id=editor.org_id,
            user_id=editor.user.id,
            admin=editor.admin,
        )[0]

    def _serialize_plugins(
        self,
        plugins: list[Plugin],
        *,
        org_id: uuid.UUID,
        user_id: int | None = None,
        admin: bool = True,
    ) -> list[PluginPayload]:
        """Load components once for the requested definitions, preserving order."""
        if not plugins:
            return []
        plugin_ids = [plugin.id for plugin in plugins]
        loaded = load_components(plugin_ids)
        enabled_ids = self.org_activations.enabled_plugin_ids(
            org_id, plugin_ids=plugin_ids
        )
        return [
            serialize_plugin(
                plugin,
                loaded[plugin.id],
                org_enabled=plugin.id in enabled_ids,
                editable=self.can_edit(plugin, user_id=user_id, admin=admin),
                org_id=org_id,
            )
            for plugin in plugins
        ]
