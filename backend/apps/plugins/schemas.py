"""Pydantic schemas for the plugins REST API."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Literal

from ninja import Schema
from pydantic import ConfigDict, Field, JsonValue, model_serializer
from typing_extensions import TypedDict

from apps.credentials.enums import CredentialType
from apps.plugins.enums import DEFAULT_SETUP_TIMEOUT_SECONDS, MAX_SETUP_TIMEOUT_SECONDS
from apps.plugins.models import PluginOriginValue, PluginScope, PluginTransport

#: An icon reference: the SHA-256 of a stored, sanitized icon.
IconRef = Field(default=None, pattern=r"^[0-9a-f]{64}$")
#: Content hash of a stored skill file.
BlobRef = Field(pattern=r"^[0-9a-f]{64}$")
#: Sections of the plugin lists ("" when uncategorized).
PluginCategoryValue = Literal[
    "",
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
]
PluginSettingTypeValue = Literal["text", "url", "number", "boolean", "select"]


class DesktopResource(Schema):
    """Runner-managed display activation policy."""

    model_config = ConfigDict(extra="forbid")
    activation: Literal["server_start", "first_tool"] = "server_start"


class DesktopResourceDict(TypedDict):
    """A managed desktop declaration as serialized."""

    activation: Literal["server_start", "first_tool"]


class PluginResourcesDict(TypedDict, total=False):
    """Declared runtime resources as serialized; ``desktop`` only when declared."""

    desktop: DesktopResourceDict


class PluginResources(Schema):
    """Declared runtime resources; omission means no managed desktop."""

    model_config = ConfigDict(extra="forbid")
    desktop: DesktopResource | None = None

    @model_serializer
    def serialize_resources(self) -> PluginResourcesDict:
        """Absent resources serialize as {}, not a null desktop declaration."""
        if self.desktop is None:
            return {}
        return {"desktop": {"activation": self.desktop.activation}}


class PluginResourcesOut(PluginResources):
    """Declared runtime resources as returned (its own response schema)."""


# --- Nested component inputs ---


class McpToolPolicy(Schema):
    """Explicit model exposure and managed lifecycle for one MCP server.

    ``exposed_tools`` (None: all) limits what the model sees;
    ``hidden_tools`` are never shown to it.
    """

    model_config = ConfigDict(extra="forbid")
    exposed_tools: list[str] | None = None
    hidden_tools: list[str] = Field(default_factory=list)
    internal_tools: list[str] = Field(default_factory=list)
    desktop_tools: list[str] | None = None
    execution_tools: list[str] = Field(default_factory=list)
    omit_tools_from: list[Literal["code_mode", "deferred"]] = Field(
        default_factory=list[Literal["code_mode", "deferred"]]
    )
    on_run_end: str = ""
    desktop_kind: Literal["mcp", "computeruse"] = "mcp"
    exclusive_input: bool = False
    #: Drives the workspace's shared browser (Linux), started on demand.
    shared_browser: bool = False


class McpToolPolicyOut(McpToolPolicy):
    """An MCP server's tool policy as returned: every field present."""


class RuntimeArtifact(Schema):
    """An allowlisted runner-provisioned executable, never an arbitrary URL."""

    model_config = ConfigDict(extra="forbid")
    id: str = Field(min_length=1, max_length=64)
    version: str = Field(min_length=1, max_length=64)


class PluginSkillFileIn(Schema):
    """A supporting file of a skill folder: its path and stored content hash.

    Upload the bytes first (``POST /plugins/skills/files/``) or keep the
    hash of a stored file; ``executable`` marks scripts.
    """

    path: str = Field(min_length=1, max_length=255)
    sha256: str = BlobRef
    executable: bool = False


class PluginSkillFileOut(Schema):
    """A supporting file of a skill folder (without its bytes)."""

    path: str
    sha256: str
    size: int
    executable: bool = False


class PluginSkillIn(Schema):
    """Nested skill definition for plugin create/replace.

    ``id`` keeps an existing skill (and chat selections of it) across
    renames. A body starting with SKILL.md frontmatter may fill an empty
    name, description and the other frontmatter fields. Omitted (null)
    ``files`` and frontmatter fields keep what an existing skill has;
    ``files: []`` removes its files.
    """

    id: uuid.UUID | None = None
    name: str = ""
    slug: str = ""
    description: str = ""
    body: str
    position: int = 0
    license: str | None = Field(default=None, max_length=255)
    compatibility: str | None = Field(default=None, max_length=500)
    metadata: dict[str, str] | None = None
    allowed_tools: str | None = Field(default=None, max_length=1024)
    source_url: str | None = Field(default=None, max_length=2048)
    files: list[PluginSkillFileIn] | None = None


class PluginSkillOut(Schema):
    """A skill of a plugin: SKILL.md fields and its supporting files.

    ``allowed_tools`` is informational: OpenCuria's permission gates decide
    what the agent may run. ``source_url`` names where it was imported from.
    """

    id: uuid.UUID
    name: str
    slug: str
    description: str = ""
    body: str
    position: int
    license: str = ""
    compatibility: str = ""
    metadata: dict[str, str] = {}
    allowed_tools: str = ""
    source_url: str = ""
    files: list[PluginSkillFileOut] = []


class SkillDraftOut(Schema):
    """An imported skill to fill the plugin editor with (not saved yet).

    Its files are stored already; save them with the plugin by hash.
    """

    name: str
    description: str
    body: str
    license: str = ""
    compatibility: str = ""
    metadata: dict[str, str] = {}
    allowed_tools: str = ""
    source_url: str = ""
    files: list[PluginSkillFileOut] = []


class SkillImportIn(Schema):
    """Where to import skills from.

    A GitHub URL (repository, folder or SKILL.md), ``owner/repo`` or
    ``owner/repo/skill`` (the skills.sh form).
    """

    source: str = Field(min_length=3, max_length=2048)


class SkillImportOut(Schema):
    """Skills found at an import source, not reviewed by OpenCuria."""

    skills: list[SkillDraftOut]
    notices: list[str] = []


class SkillBlobIn(Schema):
    """One skill file to store, base64 encoded (at most 8 MiB)."""

    content_base64: str = Field(min_length=0, max_length=11_200_000)


class SkillBlobOut(Schema):
    """A stored skill file: the hash to save it with and its size."""

    sha256: str
    size: int


class SkillZipImportIn(Schema):
    """A ZIP archive of skill folders, base64 encoded (at most 8 MiB)."""

    content_base64: str = Field(min_length=4, max_length=11_200_000)


class PluginSettingIn(Schema):
    """A typed, non-secret setting of a plugin (never a secret).

    MCP servers reference it as ``{{setting.KEY}}``; setup scripts get
    ``OPENCURIA_SETTING_<KEY>``. ``options`` lists the choices of a select.
    """

    key: str = Field(min_length=1, max_length=64)
    label: str = Field(default="", max_length=255)
    description: str = Field(default="", max_length=2000)
    type: PluginSettingTypeValue = "text"
    required: bool = False
    default: str = Field(default="", max_length=1024)
    options: list[str] = []


class PluginSettingOut(Schema):
    """A setting of a plugin."""

    key: str
    label: str
    description: str = ""
    type: PluginSettingTypeValue = "text"
    required: bool = False
    default: str = ""
    options: list[str] = []


class SkillOut(Schema):
    """A skill the user can select for a chat or scheduled task."""

    id: uuid.UUID
    name: str
    description: str
    plugin_id: uuid.UUID
    plugin_name: str
    scope: Literal["personal", "organization", "builtin"]


class PluginMcpServerIn(Schema):
    """Nested MCP server definition for plugin create/replace.

    ``command`` may be a whole command line (``npx -y @acme/mcp``) when
    ``args`` is empty. Secret values are referenced as
    ``{{credential.KEY}}`` of a credential requirement. Timeouts are not
    configurable.
    """

    id: uuid.UUID | None = None
    name: str
    slug: str = ""
    transport: str = "stdio"
    command: str = ""
    args: list[str] = []
    cwd: str = "/workspace"
    resources: PluginResources = Field(default_factory=PluginResources)
    tool_policy: McpToolPolicy = Field(default_factory=McpToolPolicy)
    runtime_artifact: RuntimeArtifact | None = None
    env: dict[str, str] = {}
    url: str = ""
    headers: dict[str, str] = {}
    auth_type: str = "none"
    oauth_requirement_key: str = ""


class PluginMcpServerOut(Schema):
    """An MCP server definition."""

    id: uuid.UUID
    name: str
    slug: str
    transport: PluginTransport
    command: str
    args: list[str]
    cwd: str
    resources: PluginResourcesOut = Field(default_factory=PluginResourcesOut)
    tool_policy: McpToolPolicyOut = Field(default_factory=McpToolPolicyOut)
    runtime_artifact: RuntimeArtifact | None = None
    env: dict[str, str]
    url: str
    headers: dict[str, str]
    auth_type: str = "none"
    oauth_requirement_key: str = ""


class NewCredentialServiceIn(Schema):
    """A secret service created with the plugin (personal or organization)."""

    name: str
    env_var_name: str = ""


class PluginCredentialRequirementIn(Schema):
    """A credential service the plugin needs, optionally with its credential.

    Name an existing service (``service_id``) or create one
    (``new_service``). ``credential_id`` links the credential the plugin
    always uses; ``value`` stores a new credential and links it instead
    (existing credentials never change). Without either, each workspace
    attaches its own credential of the service.
    """

    key: str
    description: str = ""
    required: bool = True
    service_id: uuid.UUID | None = None
    new_service: NewCredentialServiceIn | None = None
    credential_id: uuid.UUID | None = None
    value: str | None = None


class PluginCredentialRequirementOut(Schema):
    """A plugin-wide credential requirement (no secret values)."""

    id: uuid.UUID
    key: str
    description: str
    required: bool
    service_id: uuid.UUID
    service_name: str
    service_slug: str
    credential_type: CredentialType
    credential_id: uuid.UUID | None = None
    credential_name: str = ""
    credential_scope: Literal["personal", "organization", ""] = ""


class PluginImportIn(Schema):
    """A Claude Code plugin on GitHub: its folder link or ``owner/repo/name``."""

    source: str = Field(min_length=3, max_length=2048)


class PluginImportOut(Schema):
    """Editor values from a Claude Code plugin; nothing is saved yet.

    ``mcp_config`` is an ``mcpServers`` JSON (secrets the user gives are
    ``${NAME}``, settings ``{{setting.KEY}}``). ``notices`` name what was
    converted or left out.
    """

    name: str
    description: str = ""
    category: PluginCategoryValue = ""
    website_url: str = ""
    repository_url: str = ""
    skills: list[SkillDraftOut] = []
    mcp_config: dict[str, JsonValue] = {}
    settings: list[PluginSettingOut] = []
    setup_script_linux: str = ""
    notices: list[str] = []


# --- Plugin inputs / outputs ---


class PluginCreateIn(Schema):
    """Payload for creating a personal or organization plugin.

    ``icon`` names an icon the registry import stored; ``registry_*`` and the
    links record which MCP Registry entry the plugin was made from.
    """

    name: str
    slug: str = ""
    scope: Literal["personal", "organization"] = "personal"
    description: str = ""
    enabled: bool = True
    published: bool = True
    icon: str | None = IconRef
    registry_name: str = Field(default="", max_length=255)
    registry_version: str = Field(default="", max_length=64)
    website_url: str = Field(default="", max_length=2048)
    repository_url: str = Field(default="", max_length=2048)
    category: PluginCategoryValue = ""
    skills: list[PluginSkillIn] = []
    mcp_servers: list[PluginMcpServerIn] = []
    credential_requirements: list[PluginCredentialRequirementIn] = []
    settings: list[PluginSettingIn] = []
    setup_script_linux: str = ""
    setup_script_windows: str = ""
    setup_timeout_seconds: int = Field(
        default=DEFAULT_SETUP_TIMEOUT_SECONDS, ge=30, le=MAX_SETUP_TIMEOUT_SECONDS
    )


class PluginUpdateIn(Schema):
    """Payload for replacing plugin metadata + full component lists.

    Omitted fields stay; an empty ``icon`` removes the icon.
    """

    name: str | None = None
    slug: str | None = None
    description: str | None = None
    enabled: bool | None = None
    published: bool | None = None
    icon: str | None = Field(default=None, pattern=r"^([0-9a-f]{64})?$")
    registry_name: str | None = Field(default=None, max_length=255)
    registry_version: str | None = Field(default=None, max_length=64)
    website_url: str | None = Field(default=None, max_length=2048)
    repository_url: str | None = Field(default=None, max_length=2048)
    category: PluginCategoryValue | None = None
    skills: list[PluginSkillIn] | None = None
    mcp_servers: list[PluginMcpServerIn] | None = None
    credential_requirements: list[PluginCredentialRequirementIn] | None = None
    settings: list[PluginSettingIn] | None = None
    setup_script_linux: str | None = None
    setup_script_windows: str | None = None
    setup_timeout_seconds: int | None = Field(
        default=None, ge=30, le=MAX_SETUP_TIMEOUT_SECONDS
    )


class PluginOut(Schema):
    """A plugin with nested components and availability.

    ``origin``: ``catalog`` (integrations OpenCuria curates),
    ``organization`` or ``personal``; core plugins are not listed.
    ``scope`` says who manages it (``builtin``: OpenCuria).
    ``available``: can be enabled in the caller's workspaces (personal
    plugins always; others once released for the organization).
    ``editable``: the caller may change or delete it. ``icon_url`` is
    relative to the API base URL and public. ``has_setup``: the plugin
    installs software into workspaces (members do not get the scripts).
    """

    id: uuid.UUID
    name: str
    slug: str
    description: str
    enabled: bool
    published: bool
    organization_id: uuid.UUID | None = None
    origin: PluginOriginValue = "catalog"
    scope: Literal["personal", "organization", "builtin"] = "builtin"
    icon_url: str | None = None
    website_url: str = ""
    repository_url: str = ""
    registry_name: str = ""
    registry_version: str = ""
    category: PluginCategoryValue = ""
    is_global: bool = False
    org_enabled: bool = False
    available: bool = False
    editable: bool = False
    skills: list[PluginSkillOut] = []
    mcp_servers: list[PluginMcpServerOut] = []
    credential_requirements: list[PluginCredentialRequirementOut] = []
    settings: list[PluginSettingOut] = []
    has_setup: bool = False
    setup_script_linux: str = ""
    setup_script_windows: str = ""
    setup_timeout_seconds: int = DEFAULT_SETUP_TIMEOUT_SECONDS
    created_at: datetime
    updated_at: datetime


class PluginActivationIn(Schema):
    """Toggle org-wide activation of a plugin."""

    active: bool


class CorePluginOut(Schema):
    """A core capability and whether the organization keeps it on."""

    id: uuid.UUID
    name: str
    description: str
    enabled: bool


class CorePluginIn(Schema):
    """Switch a core capability on or off for the organization."""

    enabled: bool


class RegistryServerOut(Schema):
    """An MCP Registry search result (third-party metadata, not reviewed).

    ``integration_id`` names the catalog integration of the same entry.
    """

    name: str
    version: str
    title: str
    description: str
    website_url: str = ""
    repository_url: str = ""
    remote: bool = False
    integration_id: uuid.UUID | None = None


class RegistryImportIn(Schema):
    """The registry entry to fill the plugin editor with."""

    name: str = Field(min_length=3, max_length=255)
    version: str = Field(default="latest", min_length=1, max_length=64)


class RegistryImportOut(Schema):
    """Editor values from a registry entry; nothing is saved yet.

    ``mcp_config`` is an ``mcpServers`` JSON (secrets the user must give are
    ``${NAME}``, other values ``{{setting.KEY}}`` of ``settings``); ``auth`` says whether the remote signs in with OAuth and
    ``oauth_service_id`` names a matching MCP OAuth service, if one exists.
    """

    name: str
    description: str
    registry_name: str
    registry_version: str
    website_url: str = ""
    repository_url: str = ""
    icon: str | None = None
    icon_url: str | None = None
    mcp_config: dict[str, JsonValue]
    settings: list[PluginSettingOut] = []
    auth: Literal["none", "oauth"] = "none"
    oauth_service_id: uuid.UUID | None = None


# --- Service payloads (serialized for REST and MCP callers) ---


class SkillFields(TypedDict):
    """The content of a plugin skill, validated and serialized alike."""

    name: str
    slug: str
    description: str
    body: str
    position: int


class SkillFilePayload(TypedDict):
    """A supporting file of a skill as callers see it."""

    path: str
    sha256: str
    size: int
    executable: bool


class SkillExtras(TypedDict, total=False):
    """Frontmatter fields of a skill beyond name and description.

    Absent keys keep what a stored skill has.
    """

    license: str
    compatibility: str
    metadata: dict[str, str]
    allowed_tools: str
    source_url: str


class SkillPayload(SkillFields):
    """A plugin skill as callers see it."""

    id: uuid.UUID
    license: str
    compatibility: str
    metadata: dict[str, str]
    allowed_tools: str
    source_url: str
    files: list[SkillFilePayload]


class SettingPayload(TypedDict):
    """A plugin setting as callers see it."""

    key: str
    label: str
    description: str
    type: str
    required: bool
    default: str
    options: list[str]


class McpServerFields(TypedDict):
    """The definition of an MCP server, validated and serialized alike."""

    name: str
    slug: str
    transport: str
    command: str
    args: list[str]
    cwd: str
    env: dict[str, str]
    resources: dict[str, object]
    tool_policy: dict[str, object]
    url: str
    headers: dict[str, str]
    auth_type: str
    oauth_requirement_key: str


class McpServerPayload(McpServerFields):
    """An MCP server definition; members get it with its configuration blank."""

    id: uuid.UUID
    runtime_artifact: dict[str, object] | None


class CredentialView(TypedDict):
    """The plugin's own credential of a requirement, or blanks."""

    credential_id: uuid.UUID | None
    credential_name: str
    credential_scope: Literal["personal", "organization", ""]


class RequirementPayload(CredentialView):
    """A credential requirement (no secret values)."""

    id: uuid.UUID
    key: str
    description: str
    required: bool
    service_id: uuid.UUID
    service_name: str
    service_slug: str
    credential_type: str


class PluginPayload(TypedDict):
    """A plugin with its components, serialized for one caller."""

    id: uuid.UUID
    name: str
    slug: str
    description: str
    origin: str
    scope: PluginScope
    icon_url: str | None
    website_url: str
    repository_url: str
    registry_name: str
    registry_version: str
    category: str
    enabled: bool
    published: bool
    organization_id: uuid.UUID | None
    is_global: bool
    org_enabled: bool
    available: bool
    editable: bool
    skills: list[SkillPayload]
    mcp_servers: list[McpServerPayload]
    credential_requirements: list[RequirementPayload]
    settings: list[SettingPayload]
    has_setup: bool
    setup_script_linux: str
    setup_script_windows: str
    setup_timeout_seconds: int
    created_at: datetime
    updated_at: datetime


class PluginGap(TypedDict):
    """A required credential an enabled plugin lacks (metadata only)."""

    plugin_id: str
    plugin_name: str
    key: str
    service_id: str
    service_name: str
    credential_type: str


class CredentialRemovalGap(TypedDict):
    """A workspace plugin requirement a credential deletion would break."""

    workspace_id: str
    plugin_id: str
    plugin_name: str
    key: str
    service_id: str
    service_name: str


class WorkspacePluginView(TypedDict):
    """A plugin a workspace may enable, with its state and credential gaps."""

    id: uuid.UUID
    name: str
    slug: str
    description: str
    organization_id: uuid.UUID | None
    is_global: bool
    origin: str
    scope: str
    icon_url: str | None
    workspace_enabled: bool
    missing_required_credentials: list[PluginGap]
    ready: bool
