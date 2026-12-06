"""Durable provider-account state: device OAuth flows and token refresh leases."""

from __future__ import annotations

import uuid
from typing import TYPE_CHECKING, Any

from django.conf import settings
from django.db import models

from common.models import creation_timestamp, update_timestamp, uuid_primary_key

if TYPE_CHECKING:
    from datetime import datetime

    from apps.accounts.models import User
    from apps.credentials.models import Credential
    from apps.organizations.models import Organization


class ProviderOAuthFlow(models.Model):
    """One user's pending device flow and its exact target provider account."""

    class Status(models.TextChoices):
        PENDING = "pending", "Pending"
        POLLING = "polling", "Polling"
        CONSUMED = "consumed", "Consumed"
        CANCELLED = "cancelled", "Cancelled"
        EXPIRED = "expired", "Expired"
        DENIED = "denied", "Denied"

    organization_id: uuid.UUID
    user_id: int
    id = uuid_primary_key()
    organization: models.ForeignKey[Organization] = models.ForeignKey(
        "organizations.Organization",
        on_delete=models.CASCADE,
        related_name="provider_oauth_flows",
    )
    user: models.ForeignKey[User] = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="provider_oauth_flows",
    )
    target_account_id: models.UUIDField[uuid.UUID | None, uuid.UUID | None] = (
        models.UUIDField(null=True, blank=True)
    )
    label: models.CharField[str, str] = models.CharField(
        max_length=255, default="ChatGPT", blank=True
    )
    shared: models.BooleanField[bool, bool] = models.BooleanField(default=False)
    device_auth_id_encrypted: models.TextField[str, str] = models.TextField()
    user_code_encrypted: models.TextField[str, str] = models.TextField()
    interval: models.PositiveSmallIntegerField[int, int] = (
        models.PositiveSmallIntegerField(default=5)
    )
    status: models.CharField[str, str] = models.CharField(
        max_length=16, choices=Status.choices, default=Status.PENDING, db_index=True
    )
    poll_token: models.UUIDField[uuid.UUID | None, uuid.UUID | None] = models.UUIDField(
        null=True, blank=True
    )
    connected_account_id: models.CharField[str, str] = models.CharField(
        max_length=255, default="", blank=True
    )
    created_at: models.DateTimeField[datetime, datetime] = models.DateTimeField(
        auto_now_add=True, db_index=True
    )
    updated_at = update_timestamp()

    class Meta:
        db_table = "harness_provider_oauth_flow"
        indexes = [
            models.Index(
                fields=["organization", "user", "status"],
                name="harness_oauth_flow_owner_idx",
            )
        ]

    def __str__(self) -> str:
        """Return a non-secret representation."""
        return f"ProviderOAuthFlow({self.id}, status={self.status})"


class ProviderRefreshLease(models.Model):
    """One account-scoped lease shared by native and external-engine workers."""

    account_id: uuid.UUID
    account: models.OneToOneField[ProviderConnection] = models.OneToOneField(
        "harness.ProviderConnection",
        primary_key=True,
        on_delete=models.CASCADE,
        related_name="refresh_lease",
    )
    owner: models.UUIDField[uuid.UUID | None, uuid.UUID | None] = models.UUIDField(
        null=True, blank=True
    )
    generation: models.PositiveBigIntegerField[int, int] = (
        models.PositiveBigIntegerField(default=0)
    )
    expires_at: models.DateTimeField[datetime | None, datetime | None] = (
        models.DateTimeField(null=True, blank=True)
    )

    class Meta:
        db_table = "harness_provider_refresh_lease"

    def __str__(self) -> str:
        """Return a secret-free lease description."""
        return f"ProviderRefreshLease({self.account_id}, generation={self.generation})"


class ProviderType(models.TextChoices):
    """Supported LLM provider identifiers."""

    OPENROUTER = "openrouter", "OpenRouter"
    CHATGPT = "chatgpt", "ChatGPT"
    AMAZON_BEDROCK = "amazon-bedrock", "Amazon Bedrock"
    OPENAI_COMPATIBLE = "openai-compatible", "OpenAI Compatible"


class ProviderConfig(models.Model):
    """
    Org-wide helper-model defaults for metadata and voice input.

    Exactly one record per organization (OneToOne). Provider credentials
    and per-provider settings live in ``ProviderConnection``; this record
    holds helper-model choices and effort. Agent defaults live in ``AgentConfig``.
    """

    organization_id: uuid.UUID
    id = uuid_primary_key()
    organization: models.OneToOneField[Organization] = models.OneToOneField(
        "organizations.Organization",
        on_delete=models.CASCADE,
        related_name="harness_provider_config",
        help_text="Owning organization (exactly one config per org).",
    )
    small_model: models.CharField[str, str] = models.CharField(
        max_length=255,
        default="",
        blank=True,
        help_text="Cheaper model for title/compaction tasks.",
    )
    small_effort: models.CharField[str, str] = models.CharField(
        max_length=50,
        default="",
        blank=True,
        help_text="Default reasoning effort for small model.",
    )
    speech_model: models.CharField[str, str] = models.CharField(
        max_length=255,
        default="",
        blank=True,
        help_text="Speech-to-text model; empty uses the speech default.",
    )
    voice_cleanup_model: models.CharField[str, str] = models.CharField(
        max_length=255,
        default="",
        blank=True,
        help_text="Dictation cleanup model; empty inherits the small or Build model.",
    )
    created_at = creation_timestamp()
    updated_at = update_timestamp()

    class Meta:
        db_table = "harness_provider_config"
        ordering = ["-updated_at"]

    def __str__(self) -> str:
        """Return a short representation of the config."""
        return f"ProviderConfig(org={self.organization_id})"


class ProviderConnection(models.Model):
    """A named provider account scoped to one user or an organization."""

    organization_id: uuid.UUID
    user_id: int | None
    credential_id: uuid.UUID | None
    id = uuid_primary_key()
    organization: models.ForeignKey[Organization] = models.ForeignKey(
        "organizations.Organization",
        on_delete=models.CASCADE,
        related_name="provider_connections",
        help_text="Organization context owning this account.",
    )
    user: models.ForeignKey[User | None] = models.ForeignKey(
        "accounts.User",
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="provider_connections",
        help_text="Null for an organization-shared account.",
    )
    provider: models.CharField[str, str] = models.CharField(
        max_length=32,
        choices=[*ProviderType.choices, ("claude-agent", "Claude Agent")],
        help_text="Native provider identifier or the claude-agent harness provider.",
    )
    label: models.CharField[str, str] = models.CharField(
        max_length=255, default="", blank=True
    )
    credential: models.ForeignKey[Credential | None] = models.ForeignKey(
        "credentials.Credential",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="provider_accounts",
    )
    config: models.JSONField[dict[str, Any], dict[str, Any]] = models.JSONField(
        default=dict,
        blank=True,
        help_text="Non-secret provider settings (including Claude auth_type).",
    )
    deleted_at: models.DateTimeField[datetime | None, datetime | None] = (
        models.DateTimeField(null=True, blank=True, db_index=True)
    )
    created_at = creation_timestamp()
    updated_at = update_timestamp()

    class Meta:
        db_table = "harness_provider_connection"
        ordering = ["provider", "created_at", "id"]
        constraints = [
            models.UniqueConstraint(
                fields=["organization", "provider", "label"],
                condition=models.Q(user__isnull=True, deleted_at__isnull=True),
                name="provider_account_org_label_uniq",
            ),
            models.UniqueConstraint(
                fields=["organization", "user", "provider", "label"],
                condition=models.Q(user__isnull=False, deleted_at__isnull=True),
                name="provider_account_user_label_uniq",
            ),
        ]

    def __str__(self) -> str:
        """Return a secret-free description of the provider account."""
        return f"ProviderConnection(org={self.organization_id}, {self.provider})"

    @property
    def auth_type(self) -> str:
        """Return the non-secret Claude authorization method, if applicable."""
        return str((self.config or {}).get("auth_type") or "")

    @property
    def scope(self) -> str:
        """Return the account scope label."""
        return "personal" if self.user_id is not None else "organization"


class ProviderSelection(models.Model):
    """Per-user, per-organization selection for one provider."""

    organization_id: uuid.UUID
    user_id: int
    account_id: uuid.UUID | None
    id = uuid_primary_key()
    organization: models.ForeignKey[Organization] = models.ForeignKey(
        "organizations.Organization",
        on_delete=models.CASCADE,
        related_name="provider_selections",
    )
    user: models.ForeignKey[User] = models.ForeignKey(
        "accounts.User",
        on_delete=models.CASCADE,
        related_name="provider_selections",
    )
    provider: models.CharField[str, str] = models.CharField(
        max_length=32,
        choices=[*ProviderType.choices, ("claude-agent", "Claude Agent")],
    )
    account: models.ForeignKey[ProviderConnection | None] = models.ForeignKey(
        ProviderConnection,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="selections",
    )
    # An absent row, an explicit empty choice, and a revoked choice differ.
    is_revoked: models.BooleanField[bool, bool] = models.BooleanField(default=False)
    created_at = creation_timestamp()
    updated_at = update_timestamp()

    class Meta:
        db_table = "harness_provider_selection"
        constraints = [
            models.UniqueConstraint(
                fields=["organization", "user", "provider"],
                name="provider_selection_org_user_provider_uniq",
            ),
        ]

    def __str__(self) -> str:
        """Return a secret-free selection description."""
        return f"ProviderSelection(org={self.organization_id}, {self.provider})"
