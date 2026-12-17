"""Pydantic schemas for the accounts/auth REST API."""

from __future__ import annotations

import uuid
from datetime import datetime

from ninja import Schema
from pydantic import Field

# ---------------------------------------------------------------------------
# Auth schemas
# ---------------------------------------------------------------------------


class LoginIn(Schema):
    """Request schema for login."""

    email: str
    password: str


class RefreshIn(Schema):
    """Request schema for token refresh."""

    refresh_token: str


class TokenOut(Schema):
    """Response schema for JWT token pair."""

    access_token: str
    refresh_token: str


class SsoCallbackIn(Schema):
    """Request schema for OIDC authorization-code callback exchange."""

    code: str
    redirect_uri: str


class SsoProviderOut(Schema):
    """Optional SSO provider settings needed by the frontend."""

    enabled: bool
    provider: str | None = None
    authorization_endpoint: str | None = None
    client_id: str | None = None
    scope: str | None = None


class AuthProvidersOut(Schema):
    """Supported auth providers for this deployment."""

    password_enabled: bool = True
    sso: SsoProviderOut


# ---------------------------------------------------------------------------
# Own account schemas
# ---------------------------------------------------------------------------


class ProfileUpdateIn(Schema):
    """Request schema for renaming oneself; omitted names stay."""

    first_name: str | None = Field(None, max_length=150)
    last_name: str | None = Field(None, max_length=150)


class PasswordChangeIn(Schema):
    """Request schema for changing one's own password."""

    current_password: str
    new_password: str


class LoginSessionOut(Schema):
    """A signed-in device of the user."""

    id: uuid.UUID
    device: str = Field(..., description="Browser or app and operating system")
    created_at: datetime
    last_used_at: datetime
    current: bool = Field(..., description="The session of this request")


# ---------------------------------------------------------------------------
# API key schemas
# ---------------------------------------------------------------------------


class APIKeyCreateIn(Schema):
    """Request schema for creating a new API key."""

    name: str = Field(
        ..., max_length=255, description="User-defined label for this key"
    )
    expires_at: datetime | None = Field(
        None, description="Optional expiry; None = never expires"
    )
    permissions: list[str] = Field(
        default_factory=list,
        description=(
            "Allowed permission strings. Empty means all currently available "
            "permissions."
        ),
    )


class APIKeyUpdateIn(Schema):
    """Request schema for updating an API key's permissions."""

    permissions: list[str] = Field(
        default_factory=list,
        description=(
            "Allowed permission strings. Empty means all currently available "
            "permissions."
        ),
    )


class APIKeyOut(Schema):
    """Response schema for an API key (never includes the raw token)."""

    id: uuid.UUID
    name: str
    key_prefix: str
    is_active: bool
    created_at: datetime
    last_used_at: datetime | None
    expires_at: datetime | None
    permissions: list[str] = Field(default_factory=list)


class APIKeyPermissionOut(Schema):
    """A permission an API key can be granted, for the key editor."""

    value: str
    label: str
    description: str
    group: str


class APIKeyCreatedOut(APIKeyOut):
    """Response schema returned once at key creation, includes the raw token."""

    key: str = Field(
        ..., description="Full token — shown only once, cannot be retrieved again"
    )
