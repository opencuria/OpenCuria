"""Plugin tools: bundles of skills, MCP servers and credential requirements.

Agents create personal plugins for the workspace owner (admins may also
create organization plugins) and enable them in their own workspace; the
harness picks up the plugin's skills and MCP tools at the agent's next step.
"""

from __future__ import annotations

import uuid
from collections.abc import Mapping
from typing import Any

from asgiref.sync import sync_to_async

from apps.mcp_app import resolve
from apps.mcp_app.context import ToolContext
from apps.mcp_app.errors import ToolError
from apps.mcp_app.registry import ToolContract, ToolSpec, registrar
from apps.mcp_app.results import compact, paginate
from apps.mcp_app.schema import (
    OFFSET,
    JsonSchema,
    array,
    boolean,
    enum,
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
from .workspace_views import workspace_plugin_state

TOOLS: list[ToolSpec] = []
tool = registrar(TOOLS)

PLUGIN_REF = string("Plugin ID, slug or exact name.")

_STRING_MAP: JsonSchema = {"type": "object", "additionalProperties": {"type": "string"}}

PICKUP_NOTE = (
    "Agents in the workspace, including you, get its skills and MCP tools "
    "with their next step. MCP tools are named mcp__<plugin>__<server>__<tool> "
    "or similar; servers that fail to start are reported to you."
)

PLUGIN_SKILL = obj(
    {
        "name": string("Skill name, e.g. 'Release checklist'.", minLength=1),
        "description": string(
            "What the skill does and when to use it (third person, max 1024 "
            "characters). Agents only see this until they load the skill."
        ),
        "body": string(
            "Markdown instructions. A SKILL.md with name/description "
            "frontmatter is accepted as is.",
            minLength=1,
        ),
    },
    ("name", "body"),
)

SECRET: JsonSchema = {
    "anyOf": [
        {"type": "string", "minLength": 1},
        {"type": "null"},
        {
            "type": "object",
            "properties": {"credential": {"type": "string", "minLength": 1}},
            "required": ["credential"],
            "additionalProperties": False,
        },
        {
            "type": "object",
            "properties": {"per_user": {"const": True}},
            "required": ["per_user"],
            "additionalProperties": False,
        },
    ]
}

PLUGIN_MCP_SERVER = obj(
    {
        "name": string("Server name, e.g. 'GitHub'.", minLength=1),
        "transport": enum(
            ["stdio", "streamable_http", "sse"],
            "'stdio' runs command inside the workspace; 'streamable_http' or "
            "'sse' connect to url.",
            default="stdio",
        ),
        "command": string(
            "stdio only: the command line, e.g. 'npx -y @modelcontextprotocol/"
            "server-filesystem /workspace'. Runs without a shell."
        ),
        "env": {
            **_STRING_MAP,
            "description": "stdio only: environment variables (not secret). "
            "Values may reference a credential requirement as {{credential.KEY}}.",
        },
        "url": string("HTTP transports only: server URL, e.g. https://…/mcp."),
        "headers": {
            **_STRING_MAP,
            "description": "HTTP only: request headers (not secret); values may "
            "use {{credential.KEY}}.",
        },
        "secrets": {
            "type": "object",
            "additionalProperties": SECRET,
            "description": "Secret environment variables (stdio) or headers "
            "(HTTP), stored as credentials, e.g. {'GITHUB_TOKEN': 'ghp_…'} or "
            "{'Authorization': 'Bearer …'}. Per name: the value (only values "
            "the user gave you); {'credential': '<name>'} to use one of the "
            "user's credentials (see workspace_options); {'per_user': true} to "
            "let each workspace attach its own; null keeps what is set. Never "
            "put secrets into env or headers.",
        },
        "auth_type": enum(
            ["none", "oauth"],
            "'oauth' lets each user sign in via OAuth (HTTP transports only; set "
            "oauth_requirement_key).",
            default="none",
        ),
        "oauth_requirement_key": string(
            "Key of the OAuth credential requirement used by this server."
        ),
    },
    ("name",),
)

PLUGIN_REQUIREMENT = obj(
    {
        "key": string(
            "Stable key referenced as {{credential.KEY}}, e.g. 'github_token'.",
            minLength=1,
        ),
        "service": string(
            "Credential service ID, slug or name (the kind of credential, e.g. "
            "'GitHub token' or an MCP OAuth service)."
        ),
        "credential": string(
            "Optional credential ID or name the plugin always uses; otherwise "
            "each workspace attaches its own."
        ),
        "description": string("What the credential is used for."),
        "required": boolean(
            "Whether the plugin cannot work without it (default true)."
        ),
    },
    ("key", "service"),
)

PLUGIN_SETTING = obj(
    {
        "key": string(
            "Stable key referenced as {{setting.KEY}} in MCP server URLs, args, "
            "env and headers; setup scripts get OPENCURIA_SETTING_<KEY>.",
            minLength=1,
        ),
        "label": string("Label shown when the plugin is enabled."),
        "description": string("What to enter."),
        "type": enum(
            ["text", "url", "number", "boolean", "select"],
            "Value type (never a secret).",
            default="text",
        ),
        "required": boolean("Whether a value must be given."),
        "default": string("Value used when none is given."),
        "options": array(string("A choice."), "Choices of a select setting."),
    },
    ("key",),
)

COMPONENTS = {
    "description": string("What the plugin does and when to enable it."),
    "category": enum(
        [
            "development",
            "productivity",
            "documents",
            "design",
            "data",
            "monitoring",
            "security",
            "testing",
            "communication",
            "other",
        ],
        "Section of the plugin lists.",
    ),
    "skills": array(PLUGIN_SKILL, "Skills (Markdown instructions) of the plugin."),
    "skill_sources": array(
        string("GitHub link, owner/repo or owner/repo/skill (skills.sh)."),
        "Import skill folders (SKILL.md with scripts, references, assets) and add "
        "them to the skills; third-party content, not reviewed by OpenCuria.",
    ),
    "settings": array(
        PLUGIN_SETTING,
        "Typed, non-secret values each workspace gives (site URL, region).",
    ),
    "setup_script_linux": string(
        "Idempotent bash script installing what the plugin needs into Linux "
        "workspaces; runs once per workspace and version, exit 0 means ready."
    ),
    "setup_script_windows": string("The same for Windows workspaces (PowerShell)."),
    "mcp_servers": array(
        PLUGIN_MCP_SERVER, "MCP servers whose tools agents get in the workspace."
    ),
    "credential_requirements": array(
        PLUGIN_REQUIREMENT,
        "Advanced: credential services referenced as {{credential.KEY}} or by "
        "OAuth servers. For secret variables use the servers' secrets instead.",
    ),
}

ENABLE = boolean(
    "Enable the plugin in the current workspace right away (default true).",
    default=True,
)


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
                        "Release it first (plugin_set_active with organization=true)."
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
        return compact(
            {
                "workspace": workspace.name,
                "current_workspace": str(workspace.id) == str(ctx.workspace_id),
                "enabled": enabled,
                "ready": row["ready"] if row else None,
                "missing_credentials": [
                    gap.get("service_name") or gap.get("key")
                    for gap in (row or {}).get("missing_required_credentials", [])
                ]
                or None,
                "note": PICKUP_NOTE if enabled else None,
            }
        )

    return await sync_to_async(state)()


def _workspace_or_current(
    ctx: ToolContext, ref: str | None
) -> resolve.VisibleWorkspace:
    """Resolve *ref*, defaulting to the workspace the agent runs in.

    A workspace's plugins are its owner's choice, like its credentials.
    """
    return resolve.workspace(
        ctx, ref or str(ctx.workspace_id), access=WorkspaceAccess.OWNER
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
        description="""
            List plugins: integrations from OpenCuria's catalog, the
            organization's and the user's own personal plugins. A plugin bundles
            skills (Markdown instructions) and MCP servers (extra tools, e.g. a
            browser or GitHub). Catalog and organization plugins must be released
            for the organization
            (active_in_organization) before workspaces can enable them; personal
            plugins can always be enabled. enabled_here tells whether the plugin
            is enabled in the current workspace. With workspace: the usable
            plugins with enabled, ready and missing_credentials.
        """,
        member_description="""
            List the plugins the user can use: catalog integrations and
            organization plugins released for the organization and the user's own personal plugins. A
            plugin bundles skills (Markdown instructions) and MCP servers (extra
            tools, e.g. a browser or GitHub). enabled_here tells whether it is
            enabled in the current workspace. With workspace: the usable plugins
            with enabled, ready and missing_credentials.
        """,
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
            enabled_here = WorkspacePluginService().workspace_plugin_ids(
                ctx.workspace_id
            )
            rows = [
                {
                    **plugin_summary(plugin, admin=ctx.is_admin),
                    "enabled_here": plugin["id"] in enabled_here,
                }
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
    )
)
async def plugin_get(ctx: ToolContext, args: dict[str, Any]) -> dict[str, Any]:
    """Get plugin (the ``plugin_get`` tool)."""
    return await sync_to_async(
        lambda: plugin_details(resolve.plugin(ctx, args["plugin"]), admin=ctx.is_admin)
    )()


def _runs(args: dict[str, Any]) -> str:
    """Name what the call's MCP servers run, so the user sees it."""
    targets = [
        str(server.get("url") or server.get("command") or "").strip()
        for server in args.get("mcp_servers") or []
    ]
    shown = "; ".join(target for target in targets if target)
    return f" running {shown[:300]}" if shown else ""


def _create_approval(_ctx: ToolContext, args: dict[str, Any]) -> str | None:
    """Ask the user before new plugins run code and receive secrets."""
    scope = " for the whole organization" if args.get("scope") == "organization" else ""
    return f"create plugin '{args['name']}'{scope}{_runs(args)}"


def _update_approval(_ctx: ToolContext, args: dict[str, Any]) -> str | None:
    return f"change plugin '{args['plugin']}'{_runs(args)}"


def _delete_approval(_ctx: ToolContext, args: dict[str, Any]) -> str | None:
    return f"delete plugin '{args['plugin']}'"


def _activation_approval(_ctx: ToolContext, args: dict[str, Any]) -> str | None:
    """Organization releases reach every member's workspaces."""
    if not args.get("organization"):
        return None
    verb = "release" if args.get("active") else "withdraw"
    return f"{verb} plugin '{args['plugin']}' for the whole organization"


#: What plugin_create does, for admins and members alike.
_CREATE_DETAILS = (
    "from skills and MCP servers and, by default, enable it in the current "
    "workspace so you can use and test it right away (its tools arrive with your "
    "next step). Check plugin_list first and change an existing plugin with "
    "plugin_update instead of duplicating it. Store API keys the user gave you as "
    "secrets, never in env or headers."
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


def _create_schema(*, admin: bool) -> JsonSchema:
    fields: dict[str, JsonSchema] = {
        "name": string("Plugin name, e.g. 'GitHub tools'.", minLength=1),
        **COMPONENTS,
        "enable": ENABLE,
    }
    if admin:
        fields["scope"] = enum(
            ["personal", "organization"],
            "'personal' (default): only the user sees and uses it. "
            "'organization': shared with and released for all members.",
            default="personal",
        )
    return obj(fields, ("name",))


@tool(
    ToolContract(
        "plugin_create",
        title="Create plugin",
        input_schema=_create_schema(admin=True),
        description=f"Create a plugin {_CREATE_DETAILS}",
        member_schema=_create_schema(admin=False),
        member_description=f"Create a personal plugin {_CREATE_DETAILS}",
        approval=_create_approval,
    )
)
async def plugin_create(ctx: ToolContext, args: dict[str, Any]) -> dict[str, Any]:
    """Create plugin (the ``plugin_create`` tool)."""
    scope = args.get("scope", "personal")

    def create() -> tuple[PluginPayload, Any]:
        service = PluginService()
        components = plugin_components(ctx, args)
        # Resolve the workspace first: a refusal must not leave a plugin behind.
        workspace = (
            _workspace_or_current(ctx, None) if args.get("enable", True) else None
        )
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


UPDATE_SCHEMA = obj(
    {"plugin": PLUGIN_REF, "name": string("New name.", minLength=1), **COMPONENTS},
    ("plugin",),
)


@tool(
    ToolContract(
        "plugin_update",
        title="Update plugin",
        idempotent=True,
        input_schema=UPDATE_SCHEMA,
        description=(
            "Change one of the user's personal plugins or (admins) an organization "
            f"plugin; catalog integrations are read-only. {_UPDATE_DETAILS}"
        ),
        member_description=(
            f"Change one of the user's personal plugins. {_UPDATE_DETAILS}"
        ),
        approval=_update_approval,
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


def _activation_schema(*, admin: bool) -> JsonSchema:
    fields: dict[str, JsonSchema] = {
        "plugin": PLUGIN_REF,
        "active": boolean("true to enable, false to disable."),
        "workspace": string("Workspace ID or name; defaults to the current workspace."),
    }
    if admin:
        fields["organization"] = boolean(
            "true releases (or withdraws) a catalog or organization plugin for "
            "the whole organization instead of one workspace.",
            default=False,
        )
    return obj(fields, ("plugin", "active"))


@tool(
    ToolContract(
        "plugin_set_active",
        title="Enable or disable plugin",
        idempotent=True,
        input_schema=_activation_schema(admin=True),
        description="""
            Enable or disable a plugin in a workspace (default: the current one);
            its agents get or lose the plugin's skills and MCP tools with their
            next step. With organization=true, release or withdraw a catalog or
            organization plugin for the whole organization (required before
            workspaces can enable it). Enabling fails with the missing
            credentials listed if the workspace lacks a required credential;
            attach one with workspace_update.
        """,
        member_schema=_activation_schema(admin=False),
        member_description="""
            Enable or disable a plugin in a workspace (default: the current one);
            its agents get or lose the plugin's skills and MCP tools with their
            next step. Enabling fails with the missing credentials listed if the
            workspace lacks a required credential; attach one with
            workspace_update.
        """,
        approval=_activation_approval,
    )
)
async def plugin_set_active(ctx: ToolContext, args: dict[str, Any]) -> dict[str, Any]:
    """Enable or disable plugin (the ``plugin_set_active`` tool)."""
    active = bool(args["active"])
    if args.get("organization"):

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
