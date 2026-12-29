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
class WebsiteLoginInput:
    """A website login to create or change; None keeps a field on update.

    ``totp_seed`` "" removes the seed. Password and seed are plaintext and
    only ever encrypted.
    """

    username: str | None = None
    password: str | None = None
    totp_seed: str | None = None
    allowed_origins: tuple[str, ...] | None = None


@dataclass(frozen=True)
class CredentialUse:
    """Who used a website login where, for its usage log (never values)."""

    credential_id: uuid.UUID
    user_id: int | None
    workspace_id: uuid.UUID | None
    workspace_name: str
    chat_id: uuid.UUID | None
    origin: str
    result: str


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


@dataclass(frozen=True)
class WorkspaceScope:
    """The id, owner and organization of a workspace.

    The runners app owns the workspace model, which this app may not import;
    :meth:`of` reads the fields from a workspace with its runner loaded.
    """

    id: uuid.UUID
    owner_id: int | None
    organization_id: uuid.UUID | None

    @classmethod
    def of(cls, workspace: object) -> WorkspaceScope | None:
        """Read the scope of a workspace (None without one).

        A missing owner or organization reads as None.
        """
        workspace_id: object = getattr(workspace, "id", None)
        if workspace_id is None:
            return None
        owner_id: object = getattr(workspace, "created_by_id", None)
        organization_id: object = getattr(workspace, "organization_id", None)
        return cls(
            id=(
                workspace_id
                if isinstance(workspace_id, uuid.UUID)
                else uuid.UUID(str(workspace_id))
            ),
            owner_id=owner_id if isinstance(owner_id, int) else None,
            organization_id=(
                organization_id if isinstance(organization_id, uuid.UUID) else None
            ),
        )
