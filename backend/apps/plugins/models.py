"""
Database models for the plugins app.

A ``Plugin`` has one of three scopes:

- built-in (``organization`` and ``owner`` null, managed by platform staff),
- organization (``organization`` set, managed by its admins),
- personal (``owner`` set, visible to and managed by that user in all of
  their organizations).

Plugins carry relational components:

- ``PluginSkill`` -- Markdown instructions with a description that tells
  agents when to load them, ordered by ``position``. Skills only exist
  inside plugins.
- ``PluginMcpServer`` -- MCP server definitions (stdio, HTTP/SSE or built-in).
  ``command`` is a single executable; ``args`` are never joined into a
  shell string. ``env``/``headers`` values may contain credential
  placeholders of the form ``{{credential.KEY}}``.
- ``PluginCredentialRequirement`` -- the one link between plugins and
  credentials: the plugin needs a credential of a ``CredentialService``
  (n:m), and may name the concrete ``Credential`` to use everywhere. Without
  one, each workspace attaches its own credential of that service.

Activations:

- ``OrgPluginActivation`` -- row existence means a built-in or organization
  plugin is released org-wide. Personal plugins need no release.
- ``WorkspacePluginActivation`` -- per-workspace opt-in. Rows survive org
  deactivation (temporarily ineffective until re-enabled).
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import TYPE_CHECKING, Final, Literal

from django.conf import settings
from django.db import models
from pydantic import JsonValue

from apps.organizations.models import optional_organization

if TYPE_CHECKING:
    from django.db.models.fields.related_descriptors import RelatedManager

    from apps.accounts.models import User
    from apps.credentials.models import Credential, CredentialService
    from apps.organizations.models import Organization

SCOPE_PERSONAL: Final = "personal"
SCOPE_ORGANIZATION: Final = "organization"
SCOPE_BUILTIN: Final = "builtin"
#: Who manages a plugin: its owner, its organization's admins, or staff.
PluginScope = Literal["personal", "organization", "builtin"]
#: A JSON object column (MCP resources, tool policy, runtime artifact).
JsonObject = dict[str, JsonValue]


class PluginTransport(models.TextChoices):
    """Supported MCP transports for a plugin MCP server.

    ``builtin`` is reserved for the seeded OpenCuria plugin: OpenCuria's own
    management MCP server, served in-process to the workspace agent.
    """

    STDIO = "stdio", "STDIO"
    STREAMABLE_HTTP = "streamable_http", "Streamable HTTP"
    SSE = "sse", "SSE"
    BUILTIN = "builtin", "Built-in"


class Plugin(models.Model):
    """A plugin definition (built-in, organization or personal)."""

    id: models.UUIDField[uuid.UUID, uuid.UUID] = models.UUIDField(
        primary_key=True, default=uuid.uuid4, editable=False
    )
    organization = optional_organization(
        related_name="plugins",
        help_text="Null for built-in and personal plugins; set for org plugins.",
    )
    organization_id: uuid.UUID | None
    owner: models.ForeignKey[User | None] = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="personal_plugins",
        help_text="Set for personal plugins (mutually exclusive with organization).",
    )
    owner_id: int | None
    created_by: models.ForeignKey[User | None] = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="created_plugins",
    )
    created_by_id: int | None
    name: models.CharField[str, str] = models.CharField(max_length=255)
    slug: models.SlugField[str, str] = models.SlugField(max_length=255)
    description: models.TextField[str, str] = models.TextField(blank=True, default="")
    enabled: models.BooleanField[bool, bool] = models.BooleanField(
        default=True,
        help_text="Whether the plugin definition is enabled (staff switch).",
    )
    published: models.BooleanField[bool, bool] = models.BooleanField(
        default=True,
        help_text="Whether the plugin is visible for org/workspace activation.",
    )
    created_at: models.DateTimeField[datetime, datetime] = models.DateTimeField(
        auto_now_add=True
    )
    updated_at: models.DateTimeField[datetime, datetime] = models.DateTimeField(
        auto_now=True
    )

    class Meta:
        db_table = "plugins_plugin"
        ordering = ["name"]
        constraints = [
            models.UniqueConstraint(
                fields=["slug"],
                condition=models.Q(organization__isnull=True, owner__isnull=True),
                name="unique_global_plugin_slug",
            ),
            models.UniqueConstraint(
                fields=["organization", "slug"],
                condition=models.Q(organization__isnull=False),
                name="unique_org_plugin_slug",
            ),
            models.UniqueConstraint(
                fields=["owner", "slug"],
                condition=models.Q(owner__isnull=False),
                name="unique_personal_plugin_slug",
            ),
            models.CheckConstraint(
                condition=~models.Q(organization__isnull=False, owner__isnull=False),
                name="plugin_scope_exclusive",
            ),
        ]

    # Reverse relations of the components (declared for the type checker).
    skills: RelatedManager[PluginSkill]
    mcp_servers: RelatedManager[PluginMcpServer]
    credential_requirements: RelatedManager[PluginCredentialRequirement]

    def __str__(self) -> str:
        return self.name

    @property
    def scope(self) -> PluginScope:
        """``personal``, ``organization`` or ``builtin``."""
        if self.owner_id is not None:
            return SCOPE_PERSONAL
        return SCOPE_ORGANIZATION if self.organization_id is not None else SCOPE_BUILTIN


class PluginSkill(models.Model):
    """Markdown instructions belonging to a plugin (an Agent Skill)."""

    id: models.UUIDField[uuid.UUID, uuid.UUID] = models.UUIDField(
        primary_key=True, default=uuid.uuid4, editable=False
    )
    plugin: models.ForeignKey[Plugin] = models.ForeignKey(
        Plugin,
        on_delete=models.CASCADE,
        related_name="plugin_skills",
    )
    plugin_id: uuid.UUID
    name: models.CharField[str, str] = models.CharField(max_length=255)
    slug: models.SlugField[str, str] = models.SlugField(max_length=255)
    description: models.TextField[str, str] = models.TextField(
        blank=True,
        default="",
        help_text="What the skill does and when to use it; agents see only this "
        "until they load the skill.",
    )
    body: models.TextField[str, str] = models.TextField(
        help_text="Markdown instructions of the skill."
    )
    position: models.PositiveIntegerField[int, int] = models.PositiveIntegerField(
        default=0
    )
    created_at: models.DateTimeField[datetime, datetime] = models.DateTimeField(
        auto_now_add=True
    )
    updated_at: models.DateTimeField[datetime, datetime] = models.DateTimeField(
        auto_now=True
    )

    class Meta:
        db_table = "plugins_skill"
        ordering = ["position", "name"]
        constraints = [
            models.UniqueConstraint(
                fields=["plugin", "slug"],
                name="unique_plugin_skill_slug",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.plugin_id}:{self.slug}"


class PluginMcpServer(models.Model):
    """An MCP server definition belonging to a plugin."""

    id: models.UUIDField[uuid.UUID, uuid.UUID] = models.UUIDField(
        primary_key=True, default=uuid.uuid4, editable=False
    )
    plugin: models.ForeignKey[Plugin] = models.ForeignKey(
        Plugin,
        on_delete=models.CASCADE,
        related_name="mcp_servers",
    )
    plugin_id: uuid.UUID
    name: models.CharField[str, str] = models.CharField(max_length=255)
    slug: models.SlugField[str, str] = models.SlugField(max_length=255)
    transport: models.CharField[str, str] = models.CharField(
        max_length=20,
        choices=PluginTransport.choices,
        default=PluginTransport.STDIO,
    )
    command: models.CharField[str, str] = models.CharField(
        max_length=1024,
        blank=True,
        default="",
        help_text="Single executable for stdio transport (no shell).",
    )
    args: models.JSONField[list[str], list[str]] = models.JSONField(
        default=list,
        blank=True,
        help_text="Argument list (never joined into a shell string).",
    )
    cwd: models.CharField[str, str] = models.CharField(
        max_length=1024, blank=True, default="/workspace"
    )
    env: models.JSONField[dict[str, str], dict[str, str]] = models.JSONField(
        default=dict,
        blank=True,
        help_text="Env mapping; values may use {{credential.KEY}} placeholders.",
    )
    resources: models.JSONField[JsonObject, JsonObject] = models.JSONField(
        default=dict, blank=True
    )
    tool_policy: models.JSONField[JsonObject, JsonObject] = models.JSONField(
        default=dict, blank=True
    )
    runtime_artifact: models.JSONField[JsonObject, JsonObject] = models.JSONField(
        default=dict, blank=True
    )
    url: models.CharField[str, str] = models.CharField(
        max_length=2048, blank=True, default=""
    )
    headers: models.JSONField[dict[str, str], dict[str, str]] = models.JSONField(
        default=dict,
        blank=True,
        help_text="Header mapping; values may use {{credential.KEY}} placeholders.",
    )
    auth_type: models.CharField[str, str] = models.CharField(
        max_length=16,
        choices=[("none", "None"), ("oauth", "OAuth")],
        default="none",
    )
    oauth_requirement_key: models.SlugField[str, str] = models.SlugField(
        max_length=255, blank=True, default=""
    )
    # Internal tuning for built-in servers; user-defined servers use defaults.
    startup_timeout_seconds: models.PositiveIntegerField[int, int] = (
        models.PositiveIntegerField(default=60)
    )
    request_timeout_seconds: models.PositiveIntegerField[int, int] = (
        models.PositiveIntegerField(default=600)
    )
    created_at: models.DateTimeField[datetime, datetime] = models.DateTimeField(
        auto_now_add=True
    )
    updated_at: models.DateTimeField[datetime, datetime] = models.DateTimeField(
        auto_now=True
    )

    class Meta:
        db_table = "plugins_mcp_server"
        ordering = ["name"]
        constraints = [
            models.UniqueConstraint(
                fields=["plugin", "slug"],
                name="unique_plugin_mcp_server_slug",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.plugin_id}:{self.slug}"


class PluginCredentialRequirement(models.Model):
    """A credential service a plugin needs, optionally with its credential."""

    id: models.UUIDField[uuid.UUID, uuid.UUID] = models.UUIDField(
        primary_key=True, default=uuid.uuid4, editable=False
    )
    plugin: models.ForeignKey[Plugin] = models.ForeignKey(
        Plugin,
        on_delete=models.CASCADE,
        related_name="credential_requirements",
    )
    plugin_id: uuid.UUID
    key: models.SlugField[str, str] = models.SlugField(
        max_length=255,
        help_text="Stable requirement identifier within the plugin.",
    )
    credential_service: models.ForeignKey[CredentialService] = models.ForeignKey(
        "credentials.CredentialService",
        on_delete=models.PROTECT,
        related_name="plugin_requirements",
    )
    credential_service_id: uuid.UUID
    credential: models.ForeignKey[Credential | None] = models.ForeignKey(
        "credentials.Credential",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="plugin_requirements",
        help_text="Optional credential of credential_service the plugin always "
        "uses; otherwise each workspace attaches its own.",
    )
    credential_id: uuid.UUID | None
    required: models.BooleanField[bool, bool] = models.BooleanField(default=True)
    description: models.TextField[str, str] = models.TextField(blank=True, default="")
    created_at: models.DateTimeField[datetime, datetime] = models.DateTimeField(
        auto_now_add=True
    )
    updated_at: models.DateTimeField[datetime, datetime] = models.DateTimeField(
        auto_now=True
    )

    class Meta:
        db_table = "plugins_credential_requirement"
        ordering = ["key"]
        constraints = [
            models.UniqueConstraint(
                fields=["plugin", "key"],
                name="unique_plugin_credential_requirement_key",
            ),
            models.UniqueConstraint(
                fields=["plugin", "credential_service"],
                name="unique_plugin_credential_requirement_service",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.plugin_id}:{self.key}"


class OrgPluginActivation(models.Model):
    """Org-wide release of a plugin (row existence = enabled)."""

    id: models.UUIDField[uuid.UUID, uuid.UUID] = models.UUIDField(
        primary_key=True, default=uuid.uuid4, editable=False
    )
    organization: models.ForeignKey[Organization] = models.ForeignKey(
        "organizations.Organization",
        on_delete=models.CASCADE,
        related_name="plugin_activations",
    )
    organization_id: uuid.UUID
    plugin: models.ForeignKey[Plugin] = models.ForeignKey(
        Plugin,
        on_delete=models.CASCADE,
        related_name="org_activations",
    )
    plugin_id: uuid.UUID
    enabled_by: models.ForeignKey[User | None] = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="org_plugin_activations",
    )
    enabled_by_id: int | None
    created_at: models.DateTimeField[datetime, datetime] = models.DateTimeField(
        auto_now_add=True
    )
    updated_at: models.DateTimeField[datetime, datetime] = models.DateTimeField(
        auto_now=True
    )

    class Meta:
        db_table = "plugins_org_activation"
        ordering = ["-created_at"]
        constraints = [
            models.UniqueConstraint(
                fields=["organization", "plugin"],
                name="unique_org_plugin_activation",
            ),
        ]

    def __str__(self) -> str:
        return (
            f"OrgPluginActivation(org={self.organization_id}, plugin={self.plugin_id})"
        )


class WorkspacePluginActivation(models.Model):
    """Per-workspace opt-in for an org-enabled plugin.

    Rows are NOT deleted on org deactivation; they become temporarily
    ineffective until the org activation is restored.
    """

    id: models.UUIDField[uuid.UUID, uuid.UUID] = models.UUIDField(
        primary_key=True, default=uuid.uuid4, editable=False
    )
    # The runners app owns the workspace model, which plugins may not import.
    workspace: models.ForeignKey[models.Model] = models.ForeignKey(
        "runners.Workspace",
        on_delete=models.CASCADE,
        related_name="plugin_activations",
    )
    workspace_id: uuid.UUID
    plugin: models.ForeignKey[Plugin] = models.ForeignKey(
        Plugin,
        on_delete=models.CASCADE,
        related_name="workspace_activations",
    )
    plugin_id: uuid.UUID
    enabled_by: models.ForeignKey[User | None] = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="workspace_plugin_activations",
    )
    enabled_by_id: int | None
    created_at: models.DateTimeField[datetime, datetime] = models.DateTimeField(
        auto_now_add=True
    )
    updated_at: models.DateTimeField[datetime, datetime] = models.DateTimeField(
        auto_now=True
    )

    class Meta:
        db_table = "plugins_workspace_activation"
        ordering = ["-created_at"]
        constraints = [
            models.UniqueConstraint(
                fields=["workspace", "plugin"],
                name="unique_workspace_plugin_activation",
            ),
        ]

    def __str__(self) -> str:
        return (
            f"WorkspacePluginActivation(ws={self.workspace_id}, "
            f"plugin={self.plugin_id})"
        )
