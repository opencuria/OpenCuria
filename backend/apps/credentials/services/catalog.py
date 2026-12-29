"""Global credential services, seeded after every ``migrate``.

Staff may edit these rows in the Django admin, so a service is only created
when neither its id nor its global slug exists. A newly created service is
activated for every existing organization; later organizations get it from
``signals.py``.
"""

from __future__ import annotations

import uuid

from django.apps import AppConfig
from django.apps import apps as installed_apps
from django.apps.registry import Apps

from apps.credentials.enums import CredentialType
from apps.credentials.repositories.catalog import (
    CredentialCatalogRepository,
    CredentialServiceSeed,
)

#: Namespace of the ids of MCP OAuth services made for catalog integrations.
OAUTH_SERVICE_NAMESPACE = uuid.UUID("064ef2a8-a18f-47a7-8a26-c7ff40954ff1")
#: The one service of all website logins; the origins sit on each credential.
WEBSITE_LOGIN_SERVICE_ID = uuid.UUID("5b0c7f53-2d0e-4c1a-9f4e-8a3d6b2c1e07")

CREDENTIAL_SERVICES = (
    CredentialServiceSeed(
        id=uuid.UUID("65dab691-e337-4eb8-9c4b-204c3e75a1fa"),
        name="Claude OAuth Token",
        slug="claude-oauth-token",
        credential_type=CredentialType.ENV,
        env_var_name="CLAUDE_CODE_OAUTH_TOKEN",
        label="OAuth Token",
    ),
    CredentialServiceSeed(
        id=uuid.UUID("6375b64d-de0e-4876-af7b-b5433e3f6228"),
        name="GitHub",
        slug="github",
        credential_type=CredentialType.ENV,
        env_var_name="GITHUB_TOKEN",
        label="Personal Access Token",
    ),
    CredentialServiceSeed(
        id=uuid.UUID("23eeffaf-663d-431f-b96a-029765ac48c3"),
        name="OpenRouter",
        slug="openrouter",
        credential_type=CredentialType.ENV,
        env_var_name="OPENROUTER_API_KEY",
        label="OpenRouter API Key",
    ),
    CredentialServiceSeed(
        id=uuid.UUID("1de1b81b-fb20-497b-b17b-349e525dd927"),
        name="SSH Key",
        slug="ssh-key",
        credential_type=CredentialType.SSH_KEY,
        description="Ed25519 SSH key pair for Git and other SSH-based access.",
        label="SSH Key Pair",
    ),
    CredentialServiceSeed(
        id=uuid.UUID("74fb7e0b-5f0f-4803-a489-4a39124ad24b"),
        name="OpenAI Codex Auth",
        slug="openai-codex-auth",
        credential_type=CredentialType.FILE,
        description="Auth file for the OpenAI Codex CLI.",
        target_path="~/.codex/auth.json",
        label="auth.json",
    ),
    CredentialServiceSeed(
        id=WEBSITE_LOGIN_SERVICE_ID,
        name="Website Login",
        slug="website-login",
        credential_type=CredentialType.WEBSITE_LOGIN,
        description=(
            "User name, password and optional TOTP seed the agent fills into "
            "the workspace browser without seeing them."
        ),
        label="Website Login",
    ),
)


def seed_credential_services(using: str) -> None:
    """Create missing catalog services and activate them for existing orgs."""
    CredentialCatalogRepository.create_missing(CREDENTIAL_SERVICES, using=using)


def ensure_mcp_oauth_service(
    *, title: str, slug: str, oauth_server_url: str, using: str
) -> uuid.UUID:
    """Return the global MCP OAuth service of an MCP server URL, creating it.

    Catalog integrations that sign in with OAuth get theirs generically:
    discovery and dynamic client registration run on the server URL.
    """
    return CredentialCatalogRepository.ensure_oauth_service(
        CredentialServiceSeed(
            id=uuid.uuid5(OAUTH_SERVICE_NAMESPACE, oauth_server_url),
            name=f"{title} OAuth",
            slug=f"{slug}-oauth",
            credential_type=CredentialType.MCP_OAUTH,
            description=f"Server-side OAuth authorization for {title} MCP.",
            oauth_server_url=oauth_server_url,
            label=f"Connect {title}",
        ),
        using=using,
    )


def seed(
    sender: AppConfig, *, using: str, apps: Apps = installed_apps, **_signal: object
) -> None:
    """``post_migrate`` receiver; ``flush`` sends no ``apps`` (global registry)."""
    if apps.all_models[sender.label]:  # Empty once migrated back to zero.
        seed_credential_services(using)
