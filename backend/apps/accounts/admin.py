"""Django admin registrations for accounts, SSO identities and API keys."""

from __future__ import annotations

from django.contrib import admin
from django.contrib.auth.admin import UserAdmin

from .models import APIKey, SsoIdentity, User


@admin.register(User)
class AccountAdmin(UserAdmin[User]):
    """Accounts, administered with Django's user admin."""


@admin.register(SsoIdentity)
class SsoIdentityAdmin(admin.ModelAdmin[SsoIdentity]):
    """Bind an existing password account to its SSO identity explicitly."""

    list_display = ["user", "issuer", "subject", "created_at"]
    search_fields = ["user__email", "subject"]
    raw_id_fields = ["user"]
    readonly_fields = ["created_at"]


@admin.register(APIKey)
class APIKeyAdmin(admin.ModelAdmin[APIKey]):
    """API keys with their prefix and status; the token hash stays read-only."""

    list_display = [
        "id",
        "name",
        "user",
        "key_prefix",
        "is_active",
        "created_at",
        "expires_at",
    ]
    list_filter = ["is_active", "created_at", "expires_at"]
    search_fields = ["name", "key_prefix", "user__email"]
    readonly_fields = ["id", "key_hash", "key_prefix", "created_at", "last_used_at"]
