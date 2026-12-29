"""Enums for the credentials app."""

from __future__ import annotations

from django.db import models


class CredentialType(models.TextChoices):
    """Where a credential is stored and how it may be used."""

    ENV = "env", "Environment Variable"
    FILE = "file", "Credential File"
    SSH_KEY = "ssh_key", "SSH Key"
    MCP_OAUTH = "mcp_oauth", "MCP OAuth (server-side only)"
    PROVIDER_SECRET = "provider_secret", "Internal provider secret (server-side only)"
    WEBSITE_LOGIN = "website_login", "Website login (server-side only)"


#: Types the backend uses itself; runners never write them into a workspace.
SERVER_SIDE_CREDENTIAL_TYPES = frozenset(
    {
        CredentialType.MCP_OAUTH,
        CredentialType.PROVIDER_SECRET,
        CredentialType.WEBSITE_LOGIN,
    }
)


class CredentialUsageResult(models.TextChoices):
    """What a use of a website login did (never its values)."""

    FILLED = "filled", "Filled"
    SUBMITTED = "submitted", "Submitted"
    ORIGIN_NOT_ALLOWED = "origin_not_allowed", "Origin not allowed"
    NO_LOGIN_FORM = "no_login_form", "No login form"
