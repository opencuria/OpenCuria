"""Plugin tools: bundles of skills, MCP servers and credential requirements.

Agents create personal plugins for the workspace owner (admins may also
create organization plugins) and enable them in their own workspace; the
harness picks up the plugin's skills and MCP tools at the agent's next step.
Clients outside OpenCuria name the workspace to enable a plugin in.
"""

from __future__ import annotations

import uuid
from collections.abc import Mapping
from typing import Any

from asgiref.sync import sync_to_async

from apps.harness.permissions.approvals import Approval
from apps.mcp_app import resolve
from apps.mcp_app.context import ToolContext
from apps.mcp_app.errors import ToolError
from apps.mcp_app.registry import (
    Merge,
    PublicVariant,
    Tenancy,
    ToolContract,
    ToolSpec,
    exactly,
    registrar,
)
from apps.mcp_app.results import compact, paginate
from apps.mcp_app.schema import (
    OFFSET,
    limit,
    obj,
    string,
)
from apps.plugins.schemas import PluginPayload
from apps.plugins.services.plugin_parts import PluginSetup
from apps.plugins.services.plugins import (
    PluginChanges,
    PluginComponents,
    PluginDraft,
    PluginEditor,
    PluginService,
)
from apps.plugins.services.workspace_selection import WorkspacePluginService
from apps.runners.services.composition import get_runner_service
from apps.runners.services.domains.workspace_lifecycle import WorkspaceEdit
from common.workspace_sharing import WorkspaceAccess

from .plugin_payloads import (
    plugin_components,
    plugin_details,
    plugin_identity,
    plugin_summary,
)
from .plugin_schemas import (
    PLUGIN_REF,
    UPDATE_SCHEMA,
    activation_schema,
    create_schema,
)
from .workspace_views import workspace_plugin_state

TOOLS: list[ToolSpec] = []
tool = registrar(TOOLS)

PICKUP_NOTE = (
    "Agents in the workspace, including you, get its skills and MCP tools "
    "with their next step. MCP tools are named mcp__<plugin>__<server>__<tool> "
    "or similar; servers that fail to start are reported to you."
)
#: The pickup note for a workspace other than the caller's own.
PICKUP_NOTE_ELSEWHERE = (
    "Agents in the workspace get its skills and MCP tools with their next step."
)

#: How much of a list an approval names.
_SHOWN_CHARS = 300

#: Tools on one plugin act in an organization that sees it.
ON_PLUGIN = Tenancy(refs=("plugin",))


# ---------------------------------------------------------------------------
# Presenters
# ---------------------------------------------------------------------------


def _editable(ctx: ToolContext, ref: str, action: str) -> PluginPayload:
    plugin = resolve.plugin(ctx, ref)
    if plugin["scope"] == "builtin":
        raise ToolError(
            f"'{plugin['name']}' is an integration OpenCuria ships and cannot be "
            "changed; "
            "create your own plugin instead."
        )
    if not plugin["editable"]:
        raise ToolError(
            f"Only organization admins can {action} '{plugin['name']}'. Create "
            "a personal plugin instead."
        )
    return plugin


async def _set_workspace_plugin(
    ctx: ToolContext,
    workspace: resolve.VisibleWorkspace,
    plugin: Mapping[str, Any],
    *,
    active: bool,
) -> dict[str, Any]:
    """Enable or disable *plugin* in *workspace* and report its state there."""

    def plan() -> list[uuid.UUID]:
        selected = list(WorkspacePluginService().workspace_plugin_ids(workspace.id))
        if active and plugin["id"] not in selected:
            if not plugin["available"]:
                raise ToolError(
                    f"'{plugin['name']}' is not released for the organization. "
                    + (
                        "Release it first (plugin_set_active with "
                        "organization_wide=true)."
                        if ctx.is_admin
                        else "Ask an organization admin to release it."
                    )
                )
            selected.append(plugin["id"])
        elif not active:
            selected = [value for value in selected if value != plugin["id"]]
        return selected

    selected = await sync_to_async(plan)()
    await get_runner_service().workspace_lifecycle.update_workspace(
        workspace.id,
        WorkspaceEdit(plugin_ids=selected),
        user=ctx.user,
        organization_id=ctx.organization_id,
    )

    def state() -> dict[str, Any]:
        row = next(
            (
                item
                for item in WorkspacePluginService().list_workspace_plugins(
                    workspace=workspace.record, org_id=ctx.organization_id
                )
                if item["id"] == plugin["id"]
            ),
            None,
        )
        enabled = bool(row and row["workspace_enabled"])
        own = ctx.workspace_id is not None and workspace.id == ctx.workspace_id
        note = PICKUP_NOTE if own else PICKUP_NOTE_ELSEWHERE
        return compact(
            {
                "workspace": workspace.name,
                "current_workspace": own if ctx.workspace_id is not None else None,
                "enabled": enabled,
                "ready": row["ready"] if row else None,
                "missing_credentials": [
                    gap.get("service_name") or gap.get("key")
                    for gap in (row or {}).get("missing_required_credentials", [])
                ]
                or None,
                "note": note if enabled else None,
            }
        )

    return await sync_to_async(state)()


def _workspace_or_current(
    ctx: ToolContext, ref: str | None
) -> resolve.VisibleWorkspace:
    """Resolve *ref*, defaulting to the workspace the agent runs in.

    A workspace's plugins are its owner's choice, like its credentials.
    """
    if not ref and ctx.workspace_id is None:
        raise ToolError("Pass workspace: the workspace to enable the plugin in.")
    return resolve.workspace(
        ctx, ref or str(ctx.workspace_id), access=WorkspaceAccess.OWNER
    )


#: What plugin_list lists, for admins and for members.
_LIST_ADMIN = (
    "List plugins: integrations from OpenCuria's catalog, the organization's and "
    "the user's own personal plugins. A plugin bundles skills (Markdown "
    "instructions) and MCP servers (extra tools, e.g. a browser or GitHub). "
    "Catalog and organization plugins must be released for the organization "
    "(active_in_organization) before workspaces can enable them; personal "
    "plugins can always be enabled."
)
_LIST_MEMBER = (
    "List the plugins the user can use: catalog integrations and organization "
    "plugins released for the organization and the user's own personal plugins. "
    "A plugin bundles skills (Markdown instructions) and MCP servers (extra "
    "tools, e.g. a browser or GitHub)."
)
#: For agents: whether a plugin is enabled where they run.
_ENABLED_HERE = " enabled_here tells whether it is enabled in the current workspace."
_WITH_WORKSPACE = (
    " With workspace: the plugins usable there with enabled, ready and "
    "missing_credentials."
)


@tool(
    ToolContract(
        "plugin_list",
        title="List plugins",
        read_only=True,
        input_schema=obj(
            {
                "workspace": string(
                    "Optional workspace ID or name: list the plugins usable there with "
                    "enabled/ready state and missing credentials."
                ),
                "query": string(
                    "Optional case-insensitive filter on name or description."
                ),
                "limit": limit(50, 200),
                "offset": OFFSET,
            }
        ),
        description=_LIST_ADMIN + _ENABLED_HERE + _WITH_WORKSPACE,
        member_description=_LIST_MEMBER + _ENABLED_HERE + _WITH_WORKSPACE,
        tenancy=Tenancy(refs=("workspace",), merge=Merge("plugins", sort_key="name")),
        public=PublicVariant(
            description=_LIST_ADMIN + _WITH_WORKSPACE,
            member_description=_LIST_MEMBER + _WITH_WORKSPACE,
        ),
    )
)
async def plugin_list(ctx: ToolContext, args: dict[str, Any]) -> dict[str, Any]:
    """List plugins (the ``plugin_list`` tool)."""

    def build() -> dict[str, Any]:
        query = (args.get("query") or "").strip().casefold()
        if args.get("workspace"):
            workspace = resolve.workspace(
                ctx, args["workspace"], access=WorkspaceAccess.OWNER
            )
            rows: list[dict[str, Any]] = [
                compact({**plugin_identity(plugin), **workspace_plugin_state(plugin)})
                for plugin in WorkspacePluginService().list_workspace_plugins(
                    workspace=workspace.record, org_id=ctx.organization_id
                )
            ]
        else:
            enabled_here = (
                None
                if ctx.workspace_id is None
                else WorkspacePluginService().workspace_plugin_ids(ctx.workspace_id)
            )
            rows = [
                compact(
                    {
                        **plugin_summary(plugin, admin=ctx.is_admin),
                        "enabled_here": None
                        if enabled_here is None
                        else plugin["id"] in enabled_here,
                    }
                )
                for plugin in PluginService().list_visible(
                    org_id=ctx.organization_id, user=ctx.user, admin=ctx.is_admin
                )
            ]
        rows = [
            row
            for row in rows
            if not query
            or query in row["name"].casefold()
            or query in (row.get("description") or "").casefold()
        ]
        page, meta = paginate(
            rows, limit=args.get("limit", 50), offset=args.get("offset", 0)
        )
        return {"plugins": page, **meta}

    return await sync_to_async(build)()


@tool(
    ToolContract(
        "plugin_get",
        title="Get plugin",
        read_only=True,
        input_schema=obj({"plugin": PLUGIN_REF}, ("plugin",)),
        description="""
            Get a plugin's full definition: skills with their Markdown, MCP server
            configuration (secret values are never shown, only their names;
            credentials appear as {{credential.KEY}} placeholders) and credential
            requirements.
        """,
        member_description="""
            Get a plugin: its skills with their Markdown, its MCP servers (full
            configuration for the user's own plugins, names otherwise; secret
            values are never shown) and the credentials a workspace needs.
        """,
        tenancy=ON_PLUGIN,
    )
)
async def plugin_get(ctx: ToolContext, args: dict[str, Any]) -> dict[str, Any]:
    """Get plugin (the ``plugin_get`` tool)."""
    return await sync_to_async(
        lambda: plugin_details(resolve.plugin(ctx, args["plugin"]), admin=ctx.is_admin)
    )()


def _listed(values: list[str]) -> str:
    """Join *values* for an approval; the call itself shows what is cut here."""
    text = "; ".join(value for value in values if value)
    if len(text) <= _SHOWN_CHARS:
        return text
    return f"{text[:_SHOWN_CHARS]}… (cut, see the call)"


def _linked_credentials(args: dict[str, Any]) -> list[str]:
    """Return the user's stored credentials the plugin is to receive."""
    secrets = [
        secret
        for server in args.get("mcp_servers") or []
        for secret in (server.get("secrets") or {}).values()
        if isinstance(secret, dict)
    ]
    linked = [*secrets, *(args.get("credential_requirements") or [])]
    names = [str(item["credential"]) for item in linked if item.get("credential")]
    return list(dict.fromkeys(names))


def _contents(args: dict[str, Any]) -> str:
    """Name what the plugin runs, imports and receives, so the user sees it."""
    servers = _listed(
        [
            str(server.get("url") or server.get("command") or "").strip()
            for server in args.get("mcp_servers") or []
        ]
    )
    systems = [
        system
        for system in ("Linux", "Windows")
        if args.get(f"setup_script_{system.lower()}")
    ]
    sources = _listed([str(source) for source in args.get("skill_sources") or []])
    credentials = _listed(_linked_credentials(args))
    parts = [
        f"running {servers}" if servers else "",
        f"with a setup script for {' and '.join(systems)}" if systems else "",
        f"importing skills from {sources}" if sources else "",
        f"receiving credentials {credentials}" if credentials else "",
    ]
    shown = ", ".join(part for part in parts if part)
    return f" {shown}" if shown else ""


def _create_approval(_ctx: ToolContext, args: dict[str, Any]) -> Approval:
    """Ask the user before new plugins run code and receive secrets."""
    scope = " for the whole organization" if args.get("scope") == "organization" else ""
    return Approval(f"create plugin '{args['name']}'{scope}{_contents(args)}")


def _update_approval(_ctx: ToolContext, args: dict[str, Any]) -> Approval:
    return Approval(f"change plugin '{args['plugin']}'{_contents(args)}")


def _delete_approval(_ctx: ToolContext, args: dict[str, Any]) -> Approval:
    return Approval(f"delete plugin '{args['plugin']}'")


def _activation_approval(ctx: ToolContext, args: dict[str, Any]) -> Approval | None:
    """Organization releases reach every member's workspaces, others one of them."""
    active, plugin = args.get("active"), args["plugin"]
    if args.get("organization_wide"):
        verb = "release" if active else "withdraw"
        return Approval(f"{verb} plugin '{plugin}' for the whole organization")
    try:
        workspace = _workspace_or_current(ctx, args.get("workspace"))
    except ToolError:
        return None  # The call fails without effect.
    if workspace.id == ctx.workspace_id:
        return None
    verb = "enable" if active else "disable"
    return Approval(
        f"{verb} plugin '{plugin}' in workspace '{workspace.name}'",
        exactly(args, workspace.id),
    )


#: How plugin_create avoids duplicates and keeps secrets, for everyone alike.
_CREATE_RULES = (
    "Check plugin_list first and change an existing plugin with plugin_update "
    "instead of duplicating it. Store API keys the user gave you as secrets, "
    "never in env or headers."
)
#: What plugin_create does, for admins and members alike.
_CREATE_DETAILS = (
    "from skills and MCP servers and, by default, enable it in the current "
    "workspace so you can use and test it right away (its tools arrive with your "
    f"next step). {_CREATE_RULES}"
)
#: The same for clients outside OpenCuria, which name the workspace.
_CREATE_DETAILS_PUBLIC = (
    "from skills and MCP servers and, with workspace, enable it there: agents in "
    f"that workspace get its skills and tools with their next step. {_CREATE_RULES}"
)

#: How plugin_update changes a plugin, for admins and members alike.
_UPDATE_DETAILS = (
    "Only the fields you pass change; skills, mcp_servers and "
    "credential_requirements each replace the whole list (entries keep their "
    "identity and saved secrets by name), so read the plugin with plugin_get "
    "first and send the edited list. Agents using the plugin pick up the change "
    "with their next step."
)


def _plugin_components(components: dict[str, Any]) -> PluginComponents:
    """Return the component lists to write (absent ones keep what is stored)."""
    return PluginComponents(
        skills=components.get("skills"),
        mcp_servers=components.get("mcp_servers"),
        credential_requirements=components.get("credential_requirements"),
        settings=components.get("settings"),
    )


def _setup(args: dict[str, Any]) -> PluginSetup:
    """Return the setup scripts given (absent ones keep what is stored)."""
    return PluginSetup(
        linux=args.get("setup_script_linux"),
        windows=args.get("setup_script_windows"),
    )


def _create_target(
    ctx: ToolContext, args: dict[str, Any]
) -> resolve.VisibleWorkspace | None:
    """Return the workspace a new plugin is enabled in, if any.

    Agents enable it in their own workspace unless ``enable`` is false;
    clients outside OpenCuria name the workspace.
    """
    if args.get("workspace"):
        return _workspace_or_current(ctx, args["workspace"])
    if ctx.workspace_id is None or not args.get("enable", True):
        return None
    return _workspace_or_current(ctx, None)


@tool(
    ToolContract(
        "plugin_create",
        title="Create plugin",
        input_schema=create_schema(admin=True),
        description=f"Create a plugin {_CREATE_DETAILS}",
        member_schema=create_schema(admin=False),
        member_description=f"Create a personal plugin {_CREATE_DETAILS}",
        approval=_create_approval,
        open_world=True,
        tenancy=Tenancy(refs=("workspace",)),
        public=PublicVariant(
            description=f"Create a plugin {_CREATE_DETAILS_PUBLIC}",
            member_description=f"Create a personal plugin {_CREATE_DETAILS_PUBLIC}",
            input_schema=create_schema(admin=True, public=True),
            member_schema=create_schema(admin=False, public=True),
        ),
    )
)
async def plugin_create(ctx: ToolContext, args: dict[str, Any]) -> dict[str, Any]:
    """Create plugin (the ``plugin_create`` tool)."""
    scope = args.get("scope", "personal")

    def create() -> tuple[PluginPayload, Any]:
        service = PluginService()
        components = plugin_components(ctx, args)
        # Resolve the workspace first: a refusal must not leave a plugin behind.
        workspace = _create_target(ctx, args)
        plugin = service.create_plugin(
            PluginEditor(ctx.organization_id, ctx.user, admin=ctx.is_admin),
            PluginDraft(
                name=args["name"],
                scope=scope,
                description=args.get("description", ""),
                category=args.get("category", ""),
                setup=_setup(args),
            ),
            _plugin_components(components),
        )
        if scope == "organization":
            plugin = service.set_org_activation(
                plugin["id"], org_id=ctx.organization_id, user=ctx.user, active=True
            )
        return plugin, workspace

    plugin, workspace = await sync_to_async(create)()
    result = plugin_details(plugin, admin=ctx.is_admin)
    if workspace is not None:
        result["workspace"] = await _set_workspace_plugin(
            ctx, workspace, plugin, active=True
        )
    return result


@tool(
    ToolContract(
        "plugin_update",
        title="Update plugin",
        destructive=True,
        idempotent=True,
        open_world=True,
        input_schema=UPDATE_SCHEMA,
        description=(
            "Change one of the user's personal plugins or (admins) an organization "
            f"plugin; catalog integrations are read-only. {_UPDATE_DETAILS}"
        ),
        member_description=(
            f"Change one of the user's personal plugins. {_UPDATE_DETAILS}"
        ),
        approval=_update_approval,
        tenancy=ON_PLUGIN,
    )
)
async def plugin_update(ctx: ToolContext, args: dict[str, Any]) -> dict[str, Any]:
    """Update plugin (the ``plugin_update`` tool)."""

    def update() -> dict[str, Any]:
        plugin = _editable(ctx, args["plugin"], "change")
        components = plugin_components(ctx, args, plugin)
        updated = PluginService().update_plugin(
            plugin["id"],
            PluginEditor(ctx.organization_id, ctx.user, admin=ctx.is_admin),
            PluginChanges(
                name=args.get("name"),
                description=args.get("description"),
                category=args.get("category"),
                setup=_setup(args),
            ),
            _plugin_components(components),
        )
        return plugin_details(updated, admin=ctx.is_admin)

    return await sync_to_async(update)()


@tool(
    ToolContract(
        "plugin_delete",
        title="Delete plugin",
        destructive=True,
        input_schema=obj({"plugin": PLUGIN_REF}, ("plugin",)),
        description="""
            Permanently delete one of the user's personal plugins or (admins) an
            organization plugin. Workspaces lose its skills and MCP servers;
            credentials are kept.
        """,
        member_description="""
            Permanently delete one of the user's personal plugins. Workspaces lose
            its skills and MCP servers; credentials are kept.
        """,
        approval=_delete_approval,
        tenancy=ON_PLUGIN,
    )
)
async def plugin_delete(ctx: ToolContext, args: dict[str, Any]) -> dict[str, Any]:
    """Delete plugin (the ``plugin_delete`` tool)."""

    def delete() -> dict[str, Any]:
        plugin = _editable(ctx, args["plugin"], "delete")
        PluginService().delete_plugin(
            plugin["id"], org_id=ctx.organization_id, user=ctx.user, admin=ctx.is_admin
        )
        return {"plugin_id": plugin["id"], "name": plugin["name"], "deleted": True}

    return await sync_to_async(delete)()


@tool(
    ToolContract(
        "plugin_set_active",
        title="Enable or disable plugin",
        destructive=True,
        idempotent=True,
        input_schema=activation_schema(admin=True),
        description="""
            Enable or disable a plugin in a workspace (default: the current one);
            its agents get or lose the plugin's skills and MCP tools with their
            next step. With organization_wide=true, release or withdraw a catalog
            or organization plugin for the whole organization (required before
            workspaces can enable it). Enabling fails with the missing
            credentials listed if the workspace lacks a required credential;
            attach one with workspace_update.
        """,
        member_schema=activation_schema(admin=False),
        member_description="""
            Enable or disable a plugin in a workspace (default: the current one);
            its agents get or lose the plugin's skills and MCP tools with their
            next step. Enabling fails with the missing credentials listed if the
            workspace lacks a required credential; attach one with
            workspace_update.
        """,
        approval=_activation_approval,
        tenancy=Tenancy(refs=("workspace", "plugin")),
        public=PublicVariant(
            description="""
                Enable or disable a plugin in a workspace; its agents get or lose
                the plugin's skills and MCP tools with their next step. With
                organization_wide=true, release or withdraw a catalog or
                organization plugin for the whole organization (required before
                workspaces can enable it). Enabling fails with the missing
                credentials listed if the workspace lacks a required credential;
                attach one with workspace_update.
            """,
            member_description="""
                Enable or disable a plugin in a workspace; its agents get or lose
                the plugin's skills and MCP tools with their next step. Enabling
                fails with the missing credentials listed if the workspace lacks
                a required credential; attach one with workspace_update.
            """,
            input_schema=activation_schema(admin=True, public=True),
            member_schema=activation_schema(admin=False, public=True),
        ),
    )
)
async def plugin_set_active(ctx: ToolContext, args: dict[str, Any]) -> dict[str, Any]:
    """Enable or disable plugin (the ``plugin_set_active`` tool)."""
    active = bool(args["active"])
    if args.get("organization_wide"):

        def set_org() -> dict[str, Any]:
            ctx.require_admin("release plugins for the organization")
            plugin = resolve.plugin(ctx, args["plugin"])
            if plugin["scope"] == "personal":
                raise ToolError(
                    "Personal plugins are only for their owner; enable them per "
                    "workspace instead."
                )
            updated = PluginService().set_org_activation(
                plugin["id"], org_id=ctx.organization_id, user=ctx.user, active=active
            )
            return {"scope": "organization", **plugin_summary(updated)}

        return await sync_to_async(set_org)()

    workspace, plugin = await sync_to_async(
        lambda: (
            _workspace_or_current(ctx, args.get("workspace")),
            resolve.plugin(ctx, args["plugin"]),
        )
    )()
    state = await _set_workspace_plugin(ctx, workspace, plugin, active=active)
    return {"plugin_id": plugin["id"], "name": plugin["name"], **state}
