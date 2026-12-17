"""Arguments of the plugin tools: components, secrets, scopes and activation."""

from __future__ import annotations

from apps.mcp_app.schema import (
    JsonSchema,
    array,
    boolean,
    enum,
    obj,
    string,
)

PLUGIN_REF = string("Plugin ID, slug or exact name.")

_STRING_MAP: JsonSchema = {"type": "object", "additionalProperties": {"type": "string"}}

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
ENABLE_IN = string(
    "Workspace ID or name to enable the plugin in right away; omit to only create it."
)


def create_schema(*, admin: bool, public: bool = False) -> JsonSchema:
    """Return plugin_create's arguments for admins or members.

    Agents enable a new plugin in their own workspace (``enable``); clients
    outside OpenCuria name the workspace.
    """
    fields: dict[str, JsonSchema] = {
        "name": string("Plugin name, e.g. 'GitHub tools'.", minLength=1),
        **COMPONENTS,
    }
    if public:
        fields["workspace"] = ENABLE_IN
    else:
        fields["enable"] = ENABLE
    if admin:
        fields["scope"] = enum(
            ["personal", "organization"],
            "'personal' (default): only the user sees and uses it. "
            "'organization': shared with and released for all members.",
            default="personal",
        )
    return obj(fields, ("name",))


UPDATE_SCHEMA = obj(
    {"plugin": PLUGIN_REF, "name": string("New name.", minLength=1), **COMPONENTS},
    ("plugin",),
)


def activation_schema(*, admin: bool, public: bool = False) -> JsonSchema:
    """Return plugin_set_active's arguments for admins or members.

    Agents default to their own workspace; clients outside OpenCuria name it
    unless they release a plugin for the whole organization.
    """
    workspace = (
        "Workspace ID or name."
        if public
        else "Workspace ID or name; defaults to the current workspace."
    )
    if public and admin:
        workspace = "Workspace ID or name (not needed with organization_wide)."
    fields: dict[str, JsonSchema] = {
        "plugin": PLUGIN_REF,
        "active": boolean("true to enable, false to disable."),
        "workspace": string(workspace),
    }
    if admin:
        fields["organization_wide"] = boolean(
            "true releases (or withdraws) a catalog or organization plugin for "
            "the whole organization instead of one workspace.",
            default=False,
        )
    required = ("plugin", "active", "workspace") if public and not admin else ()
    return obj(fields, required or ("plugin", "active"))
