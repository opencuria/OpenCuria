"""Global credential services, seeded after every ``migrate``.

Staff may edit these rows in the Django admin, so a service is only created
when neither its id nor its global slug exists. A newly created service is
activated for every existing organization; later organizations get it from
``signals.py``.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from typing import Any

from django.apps import AppConfig
from django.apps import apps as installed_apps
from django.apps.registry import Apps

from .catalog_repository import CredentialCatalogRepository
from .enums import CredentialType


@dataclass(frozen=True)
class CredentialServiceSeed:
    """One global credential service of the catalog."""

    id: uuid.UUID
    name: str
    slug: str
    credential_type: str
    label: str
    description: str = ""
    env_var_name: str = ""
    target_path: str = ""
    oauth_server_url: str = ""


NOTION_OAUTH_SERVICE_ID = uuid.UUID("3293653a-257a-4f20-92fb-7d363c7c765f")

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
        id=NOTION_OAUTH_SERVICE_ID,
        name="Notion OAuth",
        slug="notion-oauth",
        credential_type=CredentialType.MCP_OAUTH,
        description="Server-side OAuth authorization for Notion MCP.",
        oauth_server_url="https://mcp.notion.com/mcp",
        label="Connect Notion",
    ),
)


def seed_credential_services(using: str) -> None:
    """Create missing catalog services and activate them for existing orgs."""
    CredentialCatalogRepository.create_missing(CREDENTIAL_SERVICES, using=using)


def seed(
    sender: AppConfig, *, using: str, apps: Apps = installed_apps, **kwargs: Any
) -> None:
    """``post_migrate`` receiver; ``flush`` sends no ``apps`` (global registry)."""
    if apps.all_models[sender.label]:  # Empty once migrated back to zero.
        seed_credential_services(using)
