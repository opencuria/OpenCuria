"""Django admin configuration for the credentials app."""

from __future__ import annotations

from django.contrib import admin

from apps.credentials.models import (
    Credential,
    CredentialService,
    OrgCredentialServiceActivation,
)


@admin.register(CredentialService)
class CredentialServiceAdmin(admin.ModelAdmin[CredentialService]):
    """Global and organization services; staff edit the global catalog here."""

    list_display = [
        "name",
        "slug",
        "organization",
        "credential_type",
        "env_var_name",
        "target_path",
        "oauth_server_url",
        "created_at",
    ]
    list_filter = ["credential_type", "organization"]
    search_fields = ["name", "slug"]
    prepopulated_fields = {"slug": ("name",)}
    fields = [
        "name",
        "slug",
        "organization",
        "description",
        "credential_type",
        "env_var_name",
        "target_path",
        "label",
        "oauth_server_url",
    ]


@admin.register(Credential)
class CredentialAdmin(admin.ModelAdmin[Credential]):
    """Credentials by owner and service; the encrypted value stays read-only."""

    list_display = ["name", "organization", "service", "created_by", "created_at"]
    list_filter = ["service", "organization"]
    readonly_fields = [
        "id",
        "encrypted_value",
        "public_key",
        "created_at",
        "updated_at",
    ]


@admin.register(OrgCredentialServiceActivation)
class OrgCredentialServiceActivationAdmin(
    admin.ModelAdmin[OrgCredentialServiceActivation]
):
    """Which services each organization has activated."""

    list_display = ["id", "organization", "credential_service", "created_at"]
    list_filter = ["organization", "credential_service"]
    search_fields = [
        "organization__name",
        "credential_service__name",
        "credential_service__slug",
    ]
    readonly_fields = ["id", "created_at"]
