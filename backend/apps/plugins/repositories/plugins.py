"""
Repository layer for the plugins app.

Encapsulates all database queries. Services never use the ORM directly.
"""

from __future__ import annotations

import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import TypedDict, TypeVar, Unpack

from django.db.models import Q, QuerySet

from apps.accounts.models import User
from apps.credentials.models import Credential, CredentialService
from apps.plugins.models import (
    OrgPluginActivation,
    OrgPluginOptOut,
    Plugin,
    PluginCredentialRequirement,
    PluginMcpServer,
    PluginOrigin,
    PluginSkill,
    WorkspacePluginActivation,
    WorkspacePluginSetup,
)


@dataclass(frozen=True)
class NewPlugin:
    """A plugin to create: personal (``owner``) or organization-owned."""

    name: str
    slug: str
    description: str
    organization_id: uuid.UUID | None
    created_by: User
    owner: User | None = None
    enabled: bool = True
    published: bool = True
    registry_name: str = ""
    registry_version: str = ""
    website_url: str = ""
    repository_url: str = ""
    icon_id: uuid.UUID | None = None
    category: str = ""
    setup_script_linux: str = ""
    setup_script_windows: str = ""
    setup_timeout_seconds: int = 900


class PluginFields(TypedDict, total=False):
    """Mutable plugin metadata; omitted (or None) fields stay."""

    #: Display name; absent or None: unchanged.
    name: str
    #: Unique slug; absent or None: unchanged.
    slug: str
    #: Description; absent or None: unchanged.
    description: str
    #: Whether the plugin may be used; absent or None: unchanged.
    enabled: bool
    #: Whether members see it; absent or None: unchanged.
    published: bool
    #: MCP Registry server the plugin was made from; absent: unchanged.
    registry_name: str
    #: Its registry version; absent: unchanged.
    registry_version: str
    #: HTTPS website shown with the plugin; absent: unchanged.
    website_url: str
    #: HTTPS source repository; absent: unchanged.
    repository_url: str
    #: Stored icon; absent: unchanged, None: no icon.
    icon_id: uuid.UUID | None
    #: Section of the plugin lists; absent: unchanged.
    category: str
    #: Setup script for Linux workspaces; absent: unchanged.
    setup_script_linux: str
    #: Setup script for Windows workspaces; absent: unchanged.
    setup_script_windows: str
    #: Time limit of a setup run; absent: unchanged.
    setup_timeout_seconds: int


class RequirementRow(TypedDict):
    """One credential requirement to store for a plugin."""

    key: str
    service: CredentialService
    credential: Credential | None
    required: bool
    description: str


_Component = TypeVar("_Component", PluginSkill, PluginMcpServer)

#: A validated component (skill or MCP server) as stored field values.
ComponentValues = Mapping[str, object]

# ---------------------------------------------------------------------------
# Plugin Repository
# ---------------------------------------------------------------------------


def _replace_components(
    model: type[_Component],
    plugin: Plugin,
    items: Sequence[ComponentValues],
    *,
    fields: tuple[str, ...],
) -> list[_Component]:
    """Replace a plugin's component rows, updating matched rows in place.

    An entry matches a stored row by its ``id`` first, then by ``slug``;
    unmatched rows are deleted and unmatched entries created.
    """
    existing = list(model.objects.filter(plugin_id=plugin.id))
    by_id = {str(row.id): row for row in existing}
    by_slug = {row.slug: row for row in existing}
    used: set[uuid.UUID] = set()
    matched: list[tuple[ComponentValues, _Component | None]] = []
    for item in items:
        row = by_id.get(str(item.get("id") or ""))
        if row is None or row.id in used:
            row = by_slug.get(str(item["slug"]))
        if row is not None and row.id in used:
            row = None
        if row is not None:
            used.add(row.id)
        matched.append((item, row))
    stale = [row.id for row in existing if row.id not in used]
    if stale:
        model.objects.filter(id__in=stale).delete()
    for item, row in matched:
        values = {key: item[key] for key in fields if key in item}
        if row is None:
            model.objects.create(plugin=plugin, **values)
            continue
        changed = [key for key, value in values.items() if getattr(row, key) != value]
        for key in changed:
            setattr(row, key, values[key])
        if changed:
            row.save(update_fields=[*changed, "updated_at"])
    return list(model.objects.filter(plugin_id=plugin.id))


def _visible(org_id: uuid.UUID, user_id: int | None, *, core: bool = False) -> Q:
    """Catalog and organization plugins, plus *user_id*'s personal plugins.

    Core plugins are no plugin list's business; the runtime asks for them.
    """
    shared = Q(owner__isnull=True) & (
        Q(organization__isnull=True) | Q(organization_id=org_id)
    )
    if not core:
        shared &= ~Q(origin=PluginOrigin.CORE.value)
    return shared | Q(owner_id=user_id) if user_id is not None else shared


def _with_icon(queryset: QuerySet[Plugin]) -> QuerySet[Plugin]:
    """Join the icon's hash and type, never its bytes."""
    return queryset.select_related("organization", "created_by", "icon").defer(
        "icon__data"
    )


class PluginRepository:
    """Data access for Plugin records."""

    @staticmethod
    def list_visible(
        org_id: uuid.UUID, user_id: int | None, *, core: bool = False
    ) -> QuerySet[Plugin]:
        """Return the plugins *user_id* sees in *org_id*, ordered by name.

        Without a user only catalog and organization plugins are returned;
        *core* adds the core plugins.
        """
        return _with_icon(
            Plugin.objects.filter(_visible(org_id, user_id, core=core))
        ).order_by("name")

    @staticmethod
    def get_visible_by_id(
        plugin_id: uuid.UUID, org_id: uuid.UUID, user_id: int | None
    ) -> Plugin | None:
        """Fetch a (non-core) plugin *user_id* sees in *org_id*."""
        return _with_icon(
            Plugin.objects.filter(_visible(org_id, user_id), id=plugin_id)
        ).first()

    @staticmethod
    def list_core() -> QuerySet[Plugin]:
        """Return the core plugins, ordered by name."""
        return _with_icon(
            Plugin.objects.filter(origin=PluginOrigin.CORE.value)
        ).order_by("name")

    @staticmethod
    def get_core(plugin_id: uuid.UUID) -> Plugin | None:
        """Fetch a core plugin by ID."""
        return Plugin.objects.filter(
            origin=PluginOrigin.CORE.value, id=plugin_id
        ).first()

    @staticmethod
    def get_personal_by_slug(slug: str, owner_id: int) -> Plugin | None:
        """Fetch one of *owner_id*'s personal plugins by slug."""
        return Plugin.objects.filter(slug=slug, owner_id=owner_id).first()

    @staticmethod
    def list_by_ids(plugin_ids: list[uuid.UUID]) -> QuerySet[Plugin]:
        """Return the plugins with *plugin_ids* (no visibility check)."""
        return Plugin.objects.filter(id__in=plugin_ids).only("id", "name")

    @staticmethod
    def get_by_id(plugin_id: uuid.UUID) -> Plugin | None:
        """Fetch a plugin by ID."""
        return _with_icon(Plugin.objects.filter(id=plugin_id)).first()

    @staticmethod
    def get_org_by_slug(slug: str, org_id: uuid.UUID) -> Plugin | None:
        """Fetch an org-owned plugin of this org by slug."""
        return Plugin.objects.filter(slug=slug, organization_id=org_id).first()

    @staticmethod
    def create(new: NewPlugin) -> Plugin:
        """Create a plugin record (personal when ``new.owner`` is set)."""
        return Plugin.objects.create(
            name=new.name,
            slug=new.slug,
            description=new.description,
            organization_id=new.organization_id,
            owner=new.owner,
            created_by=new.created_by,
            enabled=new.enabled,
            published=new.published,
            registry_name=new.registry_name,
            registry_version=new.registry_version,
            website_url=new.website_url,
            repository_url=new.repository_url,
            icon_id=new.icon_id,
            category=new.category,
            setup_script_linux=new.setup_script_linux,
            setup_script_windows=new.setup_script_windows,
            setup_timeout_seconds=new.setup_timeout_seconds,
        )

    @staticmethod
    def update(plugin: Plugin, **fields: Unpack[PluginFields]) -> Plugin:
        """Update mutable plugin metadata fields (``icon_id`` may become None)."""
        update_fields = ["updated_at"]
        for key, value in fields.items():
            if value is not None or key == "icon_id":
                setattr(plugin, key, value)
                update_fields.append(key)
        plugin.save(update_fields=update_fields)
        return plugin

    @staticmethod
    def delete(plugin_id: uuid.UUID) -> int:
        """Delete a plugin by ID. Returns number of rows deleted."""
        count, _ = Plugin.objects.filter(id=plugin_id).delete()
        return count


# ---------------------------------------------------------------------------
# Component repositories
# ---------------------------------------------------------------------------


class PluginSkillRepository:
    """Data access for PluginSkill records."""

    @staticmethod
    def list_for_plugin(plugin_id: uuid.UUID) -> QuerySet[PluginSkill]:
        """Return a plugin's skills in position order."""
        return PluginSkill.objects.filter(plugin_id=plugin_id).order_by(
            "position", "name"
        )

    @staticmethod
    def list_for_plugins(plugin_ids: list[uuid.UUID]) -> QuerySet[PluginSkill]:
        """Return the skills of several plugins, grouped by plugin."""
        return PluginSkill.objects.filter(plugin_id__in=plugin_ids).order_by(
            "plugin_id", "position", "name"
        )

    @staticmethod
    def list_usable(
        org_id: uuid.UUID, user_id: int, *, activated_ids: set[uuid.UUID]
    ) -> QuerySet[PluginSkill]:
        """Skills of the user's personal plugins and of released shared plugins."""
        shared = Q(
            plugin__owner__isnull=True,
            plugin_id__in=activated_ids,
            plugin__enabled=True,
            plugin__published=True,
        ) & (Q(plugin__organization__isnull=True) | Q(plugin__organization_id=org_id))
        return (
            PluginSkill.objects.filter(Q(plugin__owner_id=user_id) | shared)
            .select_related("plugin")
            .order_by("plugin__name", "position", "name")
        )

    @staticmethod
    def replace_for_plugin(
        plugin: Plugin, skills: Sequence[ComponentValues]
    ) -> list[PluginSkill]:
        """Replace the skill list of a plugin, keeping the IDs of kept skills.

        Entries match a stored skill by ``id`` (survives renames), then by
        slug. Stable IDs keep the skill selections of chats and scheduled
        tasks valid across edits.
        """
        return _replace_components(
            PluginSkill,
            plugin,
            skills,
            fields=(
                "name",
                "slug",
                "description",
                "body",
                "position",
                "license",
                "compatibility",
                "metadata",
                "allowed_tools",
                "source_url",
            ),
        )


class PluginMcpServerRepository:
    """Data access for PluginMcpServer records."""

    @staticmethod
    def list_for_plugin(plugin_id: uuid.UUID) -> QuerySet[PluginMcpServer]:
        """Return a plugin's MCP servers by name."""
        return PluginMcpServer.objects.filter(plugin_id=plugin_id).order_by("name")

    @staticmethod
    def list_oauth_for_plugins(
        plugin_ids: list[uuid.UUID],
    ) -> QuerySet[PluginMcpServer]:
        """Load only OAuth binding fields needed for workspace readiness."""
        return (
            PluginMcpServer.objects.filter(plugin_id__in=plugin_ids, auth_type="oauth")
            .only("plugin_id", "oauth_requirement_key", "url")
            .order_by("plugin_id", "name")
        )

    @staticmethod
    def list_for_plugins(
        plugin_ids: list[uuid.UUID],
    ) -> QuerySet[PluginMcpServer]:
        """Return the MCP servers of several plugins, grouped by plugin."""
        return PluginMcpServer.objects.filter(plugin_id__in=plugin_ids).order_by(
            "plugin_id", "name"
        )

    @staticmethod
    def list_existing(plugin_id: uuid.UUID) -> list[PluginMcpServer]:
        """Return the stored servers of one plugin, to match replacements."""
        return list(PluginMcpServer.objects.filter(plugin_id=plugin_id))

    @staticmethod
    def replace_for_plugin(
        plugin: Plugin, servers: Sequence[ComponentValues]
    ) -> list[PluginMcpServer]:
        """Replace MCP servers, retaining IDs (by ``id``, then slug)."""
        return _replace_components(
            PluginMcpServer,
            plugin,
            servers,
            fields=(
                "tool_policy",
                "runtime_artifact",
                "name",
                "slug",
                "transport",
                "command",
                "args",
                "cwd",
                "env",
                "resources",
                "url",
                "headers",
                "auth_type",
                "oauth_requirement_key",
                "startup_timeout_seconds",
                "request_timeout_seconds",
            ),
        )


class PluginCredentialRequirementRepository:
    """Data access for PluginCredentialRequirement records."""

    @staticmethod
    def list_for_plugin(
        plugin_id: uuid.UUID,
    ) -> QuerySet[PluginCredentialRequirement]:
        """Return a plugin's requirements with services and credentials."""
        return PluginCredentialRequirement.objects.filter(
            plugin_id=plugin_id
        ).select_related("credential_service", "credential", "credential__service")

    @staticmethod
    def list_for_plugins(
        plugin_ids: list[uuid.UUID],
    ) -> QuerySet[PluginCredentialRequirement]:
        """Return the requirements of several plugins."""
        return PluginCredentialRequirement.objects.filter(
            plugin_id__in=plugin_ids
        ).select_related("credential_service", "credential", "credential__service")

    @staticmethod
    def delete_for_plugin(plugin_id: uuid.UUID) -> int:
        """Delete a plugin's requirements; return the row count."""
        count, _ = PluginCredentialRequirement.objects.filter(
            plugin_id=plugin_id
        ).delete()
        return count

    @staticmethod
    def bulk_create_for_plugin(
        plugin: Plugin, prepared: Sequence[RequirementRow]
    ) -> None:
        """Persist prepared requirements for a plugin."""
        instances = [
            PluginCredentialRequirement(
                plugin=plugin,
                key=item["key"],
                credential_service=item["service"],
                credential=item["credential"],
                required=item["required"],
                description=item["description"],
            )
            for item in prepared
        ]
        if instances:
            PluginCredentialRequirement.objects.bulk_create(instances)


# ---------------------------------------------------------------------------
# Activation repositories
# ---------------------------------------------------------------------------


class OrgPluginActivationRepository:
    """Data access for OrgPluginActivation records."""

    @staticmethod
    def enabled_plugin_ids(
        org_id: uuid.UUID, *, plugin_ids: list[uuid.UUID] | None = None
    ) -> set[uuid.UUID]:
        """Return org activations, optionally restricted to requested plugins."""
        queryset = OrgPluginActivation.objects.filter(organization_id=org_id)
        if plugin_ids is not None:
            queryset = queryset.filter(plugin_id__in=plugin_ids)
        return set(queryset.values_list("plugin_id", flat=True))

    @staticmethod
    def set_enabled(
        *, org_id: uuid.UUID, plugin: Plugin, enabled_by: User | None, active: bool
    ) -> bool:
        """Create or delete the org activation row. Returns new state."""
        if active:
            OrgPluginActivation.objects.get_or_create(
                organization_id=org_id,
                plugin=plugin,
                defaults={"enabled_by": enabled_by},
            )
            return True
        OrgPluginActivation.objects.filter(
            organization_id=org_id, plugin_id=plugin.id
        ).delete()
        return False


class OrgPluginOptOutRepository:
    """Data access for OrgPluginOptOut records."""

    @staticmethod
    def plugin_ids(org_id: uuid.UUID) -> set[uuid.UUID]:
        """Return the core plugins the organization switched off."""
        return set(
            OrgPluginOptOut.objects.filter(organization_id=org_id).values_list(
                "plugin_id", flat=True
            )
        )

    @staticmethod
    def set_opted_out(
        *, org_id: uuid.UUID, plugin: Plugin, user: User | None, opted_out: bool
    ) -> None:
        """Create or delete the opt-out row."""
        if opted_out:
            OrgPluginOptOut.objects.get_or_create(
                organization_id=org_id, plugin=plugin, defaults={"disabled_by": user}
            )
            return
        OrgPluginOptOut.objects.filter(
            organization_id=org_id, plugin_id=plugin.id
        ).delete()


class WorkspacePluginActivationRepository:
    """Data access for WorkspacePluginActivation records."""

    @staticmethod
    def list_plugin_ids(workspace_id: uuid.UUID) -> list[uuid.UUID]:
        """Return persisted selections in activation order, newest first."""
        return WorkspacePluginActivationRepository.list_plugin_ids_many([workspace_id])[
            workspace_id
        ]

    @staticmethod
    def list_plugin_ids_many(
        workspace_ids: list[uuid.UUID],
    ) -> dict[uuid.UUID, list[uuid.UUID]]:
        """Read selections for authorized workspaces in activation order."""
        grouped: dict[uuid.UUID, list[uuid.UUID]] = {
            workspace_id: [] for workspace_id in workspace_ids
        }
        if not grouped:
            return grouped
        rows = WorkspacePluginActivation.objects.filter(
            workspace_id__in=grouped
        ).values_list("workspace_id", "plugin_id")
        for workspace_id, plugin_id in rows:
            grouped[workspace_id].append(plugin_id)
        return grouped

    @staticmethod
    def enabled_plugin_ids(workspace_id: uuid.UUID) -> set[uuid.UUID]:
        """Return the plugins the workspace selected."""
        return set(WorkspacePluginActivationRepository.list_plugin_ids(workspace_id))

    @staticmethod
    def selection_fingerprint(workspace_id: uuid.UUID) -> str:
        """Return the selected plugin IDs with their last change, as one string.

        Plugin edits touch ``Plugin.updated_at``; enabling, disabling and
        organization releases change the selection or its activation rows.
        Core plugins count without selection, and so do the opt-outs of the
        workspace's organization.
        """
        rows = (
            WorkspacePluginActivation.objects.filter(workspace_id=workspace_id)
            .order_by("plugin_id")
            .values_list("plugin_id", "plugin__updated_at")
        )
        # Setting values and finished setups change what a plugin offers.
        values = (
            WorkspacePluginActivation.objects.filter(workspace_id=workspace_id)
            .order_by("plugin_id")
            .values_list("plugin_id", "updated_at")
        )
        setups = (
            WorkspacePluginSetup.objects.filter(workspace_id=workspace_id)
            .order_by("plugin_id")
            .values_list("plugin_id", "status", "stamp")
        )
        core = (
            Plugin.objects.filter(origin=PluginOrigin.CORE.value)
            .order_by("id")
            .values_list("id", "updated_at")
        )
        released = OrgPluginActivation.objects.filter(
            plugin__workspace_activations__workspace_id=workspace_id
        ).values_list("organization_id", "plugin_id")
        opted_out = OrgPluginOptOut.objects.filter(
            organization__workspaces__id=workspace_id
        ).values_list("plugin_id", flat=True)
        return "|".join(
            [
                f"{pid}@{changed.isoformat() if changed else ''}"
                for pid, changed in [*rows, *core]
            ]
            + sorted(f"{org}:{pid}" for org, pid in released)
            + sorted(f"off:{pid}" for pid in opted_out)
            + [f"values:{pid}@{changed.isoformat()}" for pid, changed in values]
            + [f"setup:{pid}:{status}:{stamp}" for pid, status, stamp in setups]
        )

    @staticmethod
    def replace_for_workspace(
        workspace_id: uuid.UUID, plugin_ids: list[uuid.UUID], *, enabled_by: User | None
    ) -> None:
        """Replace activations in the caller's validated transaction scope.

        Plugins that stay enabled keep their row and setting values.
        """
        rows = WorkspacePluginActivation.objects.filter(workspace_id=workspace_id)
        rows.exclude(plugin_id__in=plugin_ids).delete()
        kept = set(rows.values_list("plugin_id", flat=True))
        added = [plugin_id for plugin_id in plugin_ids if plugin_id not in kept]
        if added:
            WorkspacePluginActivation.objects.bulk_create(
                [
                    WorkspacePluginActivation(
                        workspace_id=workspace_id,
                        plugin_id=plugin_id,
                        enabled_by=enabled_by,
                    )
                    for plugin_id in dict.fromkeys(added)
                ],
                ignore_conflicts=True,
            )
