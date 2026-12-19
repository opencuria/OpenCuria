"""
Database models for the credentials app.

Provides two models:

- ``CredentialService`` -- catalog of external services (e.g. GitHub,
  OpenAI, SSH Key): global, organization-owned (admins) or personal (a
  user's own, e.g. created with a personal plugin). Each service has
  exactly one credential type (``env``, ``file`` or ``ssh_key``).
- ``Credential`` -- user- or org-scoped credential instances, holding an
  encrypted value.  Ownership is mutually exclusive: either ``user`` or
  ``organization`` is set, but never both.  Personal credentials are
  visible across all of a user's organizations; org credentials are
  visible to all org members and only editable by admins.
- ``CredentialUsage`` -- one row per server-side use of a website login,
  never with its values.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import TYPE_CHECKING

from django.conf import settings
from django.db import models
from pydantic import JsonValue

from apps.credentials.enums import CredentialType, CredentialUsageResult
from apps.organizations.models import optional_organization
from common.models import creation_timestamp, update_timestamp, uuid_primary_key

if TYPE_CHECKING:
    from apps.accounts.models import User
    from apps.organizations.models import Organization


class CredentialService(models.Model):
    """
    A catalog entry for an external service that accepts credentials.

    Each service defines exactly one credential type and injection method.
    Global services (``organization`` null) are managed by platform staff;
    org-owned services are created through organization credential settings
    and are only visible inside their organization.
    """

    id = uuid_primary_key()
    organization = optional_organization(
        related_name="credential_services",
        help_text="Null for global services; set for organization-owned services.",
    )
    organization_id: uuid.UUID | None
    owner: models.ForeignKey[User | None] = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="personal_credential_services",
        help_text="Set for personal services, e.g. created for a personal plugin "
        "(mutually exclusive with organization).",
    )
    owner_id: int | None
    name: models.CharField[str, str] = models.CharField(
        max_length=255,
        help_text="Human-readable service name (e.g. 'GitHub').",
    )
    slug: models.SlugField[str, str] = models.SlugField(
        max_length=255,
        help_text="URL-safe identifier (e.g. 'github').",
    )
    description: models.TextField[str, str] = models.TextField(
        blank=True,
        default="",
        help_text="Optional description shown to users.",
    )
    credential_type: models.CharField[str, str] = models.CharField(
        max_length=20,
        choices=CredentialType.choices,
        default=CredentialType.ENV,
        help_text="How this credential is injected into a workspace.",
    )
    env_var_name: models.CharField[str, str] = models.CharField(
        max_length=255,
        blank=True,
        default="",
        help_text="Name of the environment variable (e.g. 'GITHUB_TOKEN'). "
        "Only used when credential_type is 'env'.",
    )
    target_path: models.CharField[str, str] = models.CharField(
        max_length=1024,
        blank=True,
        default="",
        help_text=(
            "Target file path inside the workspace (e.g. '~/.codex/auth.json'). "
            "Only used when credential_type is 'file'. Relative paths are "
            "resolved against the workspace HOME directory."
        ),
    )
    label: models.CharField[str, str] = models.CharField(
        max_length=255,
        blank=True,
        default="",
        help_text="Short label shown to users (e.g. 'Personal Access Token').",
    )
    created_at = creation_timestamp()
    updated_at = update_timestamp()
    oauth_server_url: models.CharField[str, str] = models.CharField(
        max_length=2048,
        blank=True,
        default="",
        help_text="Fixed HTTPS MCP resource endpoint for mcp_oauth services.",
    )

    class Meta:
        db_table = "credentials_service"
        ordering = ["name"]
        constraints = [
            models.UniqueConstraint(
                fields=["slug"],
                condition=models.Q(organization__isnull=True, owner__isnull=True),
                name="unique_global_credential_service_slug",
            ),
            models.UniqueConstraint(
                fields=["organization", "slug"],
                condition=models.Q(organization__isnull=False),
                name="unique_org_credential_service_slug",
            ),
            models.UniqueConstraint(
                fields=["owner", "slug"],
                condition=models.Q(owner__isnull=False),
                name="unique_personal_credential_service_slug",
            ),
            models.CheckConstraint(
                condition=~models.Q(organization__isnull=False, owner__isnull=False),
                name="credential_service_scope_exclusive",
            ),
        ]

    def __str__(self) -> str:
        return self.name


class Credential(models.Model):
    """
    A user- or org-scoped credential instance.

    Ownership is mutually exclusive: either ``user`` or ``organization``
    is set, never both.

    - user-owned:  visible across all of the user's organizations.
    - org-owned:   visible to all org members; only admins may edit/delete.

    Stores the credential value encrypted (Fernet). The plaintext value
    is never exposed via the API; it is only decrypted server-side when
    dispatching a workspace creation task to a runner.

    For SSH key credentials, ``encrypted_value`` holds the encrypted private
    key and ``public_key`` stores the public key in OpenSSH format. Website
    logins keep their user name and allowed origins in plain columns (shown
    to the user, checked without decrypting) and password and TOTP seed in
    ``encrypted_value`` as JSON.
    """

    id = uuid_primary_key()
    user: models.ForeignKey[User | None] = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="personal_credentials",
        help_text=(
            "Set for personal credentials (mutually exclusive with organization)."
        ),
    )
    user_id: int | None
    organization = optional_organization(
        related_name="credentials",
        help_text="Set for org credentials (mutually exclusive with user).",
    )
    organization_id: uuid.UUID | None
    service: models.ForeignKey[CredentialService] = models.ForeignKey(
        CredentialService,
        on_delete=models.CASCADE,
        related_name="credentials",
    )
    service_id: uuid.UUID
    name: models.CharField[str, str] = models.CharField(
        max_length=255,
        help_text="User-chosen display name (e.g. 'My GitHub PAT').",
    )
    encrypted_value: models.TextField[str, str] = models.TextField(
        help_text="Fernet-encrypted credential value.",
    )
    # OAuth credentials are server-side only; URL is a mutation-detection snapshot.
    oauth_server_url: models.CharField[str, str] = models.CharField(
        max_length=2048, blank=True, default=""
    )
    oauth_resource: models.CharField[str, str] = models.CharField(
        max_length=2048, blank=True, default=""
    )
    oauth_status: models.CharField[str, str] = models.CharField(
        max_length=32, blank=True, default="disconnected"
    )
    oauth_registration: models.ForeignKey[McpOAuthClientRegistration | None] = (
        models.ForeignKey(
            "credentials.McpOAuthClientRegistration",
            on_delete=models.SET_NULL,
            null=True,
            blank=True,
            related_name="credentials",
        )
    )
    oauth_registration_id: uuid.UUID | None
    public_key: models.TextField[str, str] = models.TextField(
        blank=True,
        default="",
        help_text="Public key in OpenSSH format (only for ssh_key type).",
    )
    username: models.CharField[str, str] = models.CharField(
        max_length=1024,
        blank=True,
        default="",
        help_text="User name of a website login (shown to users, never to agents).",
    )
    allowed_origins: models.JSONField[list[str], list[str]] = models.JSONField(
        default=list,
        blank=True,
        help_text="Exact https origins a website login may be filled on.",
    )
    created_by: models.ForeignKey[User | None] = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="credentials",
    )
    created_by_id: int | None
    created_at = creation_timestamp()
    updated_at = update_timestamp()

    class Meta:
        db_table = "credentials_credential"
        ordering = ["-created_at"]
        constraints = [
            models.CheckConstraint(
                condition=(
                    models.Q(user__isnull=False, organization__isnull=True)
                    | models.Q(user__isnull=True, organization__isnull=False)
                ),
                name="credential_owner_exclusive",
            )
        ]

    def __str__(self) -> str:
        return f"{self.name} ({self.service.name})"


class McpOAuthClientRegistration(models.Model):
    """Durable dynamic-client registration per endpoint and callback."""

    id = uuid_primary_key()
    server_url: models.CharField[str, str] = models.CharField(max_length=2048)
    callback_url: models.CharField[str, str] = models.CharField(max_length=2048)
    issuer: models.CharField[str, str] = models.CharField(max_length=2048)
    client_id: models.CharField[str, str] = models.CharField(max_length=2048)
    encrypted_client_secret: models.TextField[str, str] = models.TextField(
        blank=True, default=""
    )
    authorization_endpoint: models.CharField[str, str] = models.CharField(
        max_length=2048
    )
    token_endpoint: models.CharField[str, str] = models.CharField(max_length=2048)
    registration_endpoint: models.CharField[str, str] = models.CharField(
        max_length=2048, blank=True, default=""
    )
    token_endpoint_auth_method: models.CharField[str, str] = models.CharField(
        max_length=32, default="none"
    )
    scopes_supported: models.JSONField[list[str], JsonValue] = models.JSONField(
        default=list, blank=True
    )
    created_at = creation_timestamp()
    updated_at = update_timestamp()

    class Meta:
        db_table = "credentials_mcp_oauth_registration"
        constraints = [
            models.UniqueConstraint(
                fields=["server_url", "callback_url", "issuer"],
                name="unique_mcp_oauth_registration",
            )
        ]

    def __str__(self) -> str:
        return f"{self.issuer} for {self.server_url}"


class McpOAuthAuthorizationState(models.Model):
    """One-use short-lived OAuth transaction; state and verifier stay private."""

    id = uuid_primary_key()
    state_hash: models.CharField[str, str] = models.CharField(
        max_length=64, unique=True
    )
    browser_binding_hash: models.CharField[str, str] = models.CharField(max_length=64)
    encrypted_code_verifier: models.TextField[str, str] = models.TextField()
    user: models.ForeignKey[User] = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE
    )
    user_id: int
    organization: models.ForeignKey[Organization] = models.ForeignKey(
        "organizations.Organization", on_delete=models.CASCADE
    )
    organization_id: uuid.UUID
    service: models.ForeignKey[CredentialService] = models.ForeignKey(
        CredentialService, on_delete=models.CASCADE
    )
    service_id: uuid.UUID
    credential: models.ForeignKey[Credential | None] = models.ForeignKey(
        "credentials.Credential",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="oauth_authorization_states",
    )
    credential_id: uuid.UUID | None
    credential_name: models.CharField[str, str] = models.CharField(
        max_length=255, blank=True, default=""
    )
    credential_server_url_snapshot: models.CharField[str, str] = models.CharField(
        max_length=2048, blank=True, default=""
    )
    reconnect_existing: models.BooleanField[bool, bool] = models.BooleanField(
        default=False
    )
    registration_fingerprint: models.CharField[str, str] = models.CharField(
        max_length=64, blank=True, default=""
    )
    organization_credential: models.BooleanField[bool, bool] = models.BooleanField(
        default=False
    )
    server_url: models.CharField[str, str] = models.CharField(max_length=2048)
    resource: models.CharField[str, str] = models.CharField(max_length=2048)
    issuer: models.CharField[str, str] = models.CharField(max_length=2048)
    registration: models.ForeignKey[McpOAuthClientRegistration] = models.ForeignKey(
        McpOAuthClientRegistration, on_delete=models.CASCADE
    )
    registration_id: uuid.UUID
    redirect_uri: models.CharField[str, str] = models.CharField(max_length=2048)
    scope: models.CharField[str, str] = models.CharField(
        max_length=2048, blank=True, default=""
    )
    expires_at: models.DateTimeField[datetime, datetime] = models.DateTimeField()
    consumed_at: models.DateTimeField[datetime | None, datetime | None] = (
        models.DateTimeField(null=True, blank=True)
    )
    created_at = creation_timestamp()

    class Meta:
        db_table = "credentials_mcp_oauth_state"
        indexes = [
            models.Index(
                fields=["expires_at", "consumed_at"],
                name="credentials_expires_482706_idx",
            )
        ]

    def __str__(self) -> str:
        return f"OAuth authorization for {self.server_url}"


class OrgCredentialServiceActivation(models.Model):
    """
    Controls which credential services are active for an organization.

    Org admins can activate or deactivate which credential services are
    available to their members. When a new organization is created, all
    existing credential services are activated by default.
    """

    id = uuid_primary_key()
    organization: models.ForeignKey[Organization] = models.ForeignKey(
        "organizations.Organization",
        on_delete=models.CASCADE,
        related_name="credential_service_activations",
    )
    organization_id: uuid.UUID
    credential_service: models.ForeignKey[CredentialService] = models.ForeignKey(
        CredentialService,
        on_delete=models.CASCADE,
        related_name="org_activations",
    )
    credential_service_id: uuid.UUID
    created_at = creation_timestamp()

    class Meta:
        db_table = "credentials_org_service_activation"
        ordering = ["-created_at"]
        constraints = [
            models.UniqueConstraint(
                fields=["organization", "credential_service"],
                name="unique_org_credential_service_activation",
            ),
        ]

    def __str__(self) -> str:
        return (
            f"OrgCredServiceActivation(org={self.organization_id}, "
            f"svc={self.credential_service_id})"
        )


class CredentialUsage(models.Model):
    """One server-side use of a website login; values are never stored.

    Workspace and chat are plain ids with a name snapshot: the log outlives
    them, and the runners and harness apps sit above this one.
    """

    id = uuid_primary_key()
    credential: models.ForeignKey[Credential] = models.ForeignKey(
        Credential, on_delete=models.CASCADE, related_name="usages"
    )
    credential_id: uuid.UUID
    user: models.ForeignKey[User | None] = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="credential_usages",
        help_text="Whose agent run used the credential.",
    )
    user_id: int | None
    workspace_id: models.UUIDField[uuid.UUID | None, uuid.UUID | None] = (
        models.UUIDField(null=True, blank=True)
    )
    workspace_name: models.CharField[str, str] = models.CharField(
        max_length=255, blank=True, default=""
    )
    chat_id: models.UUIDField[uuid.UUID | None, uuid.UUID | None] = models.UUIDField(
        null=True, blank=True
    )
    origin: models.CharField[str, str] = models.CharField(
        max_length=2048, blank=True, default=""
    )
    result: models.CharField[str, str] = models.CharField(
        max_length=32, choices=CredentialUsageResult.choices
    )
    created_at = creation_timestamp()

    class Meta:
        db_table = "credentials_usage"
        ordering = ["-created_at"]
        indexes = [
            models.Index(
                fields=["credential", "-created_at"], name="credentials_usage_cred_idx"
            ),
            models.Index(
                fields=["workspace_id", "result"], name="credentials_usage_ws_idx"
            ),
        ]

    def __str__(self) -> str:
        return f"{self.credential_id} {self.result} on {self.origin}"
