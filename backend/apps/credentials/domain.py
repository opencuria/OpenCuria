"""Value objects the credential services, their persistence and callers share."""

from __future__ import annotations

import uuid
from dataclasses import dataclass

from apps.credentials.enums import CredentialType


@dataclass(frozen=True)
class ServiceDefinition:
    """What a credential service is called and how its credential is injected.

    ``env_var_name`` applies to ``env`` services, ``target_path`` to ``file``
    services and ``oauth_server_url`` to ``mcp_oauth`` services.
    """

    name: str
    slug: str
    credential_type: CredentialType
    description: str = ""
    env_var_name: str = ""
    target_path: str = ""
    label: str = ""
    oauth_server_url: str = ""


@dataclass(frozen=True)
class ProviderSecretScope:
    """Who an internal provider secret belongs to.

    ``user_id`` None means the organization shares the provider account.
    """

    organization_id: uuid.UUID
    user_id: int | None
    provider: str


@dataclass(frozen=True)
class ProviderSecretBinding(ProviderSecretScope):
    """The live provider account an internal provider secret belongs to."""

    account_id: uuid.UUID
