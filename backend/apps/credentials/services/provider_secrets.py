"""Encrypted JSON secrets of provider accounts, bound to their account and scope."""

from __future__ import annotations

import json
import uuid

from apps.credentials.models import Credential
from apps.credentials.repositories.credentials import (
    CredentialRepository,
    CredentialServiceRepository,
)
from common.exceptions import NotFoundError
from common.utils import decrypt_value, encrypt_value


class ProviderSecretService:
    """Store provider account secrets as internal, never-attachable credentials."""

    def __init__(self) -> None:
        self.credentials = CredentialRepository
        self.service_repo = CredentialServiceRepository

    def create_provider_secret(
        self,
        *,
        organization_id: uuid.UUID,
        user_id: int | None,
        provider: str,
        name: str,
        value: dict,
        created_by=None,
    ) -> Credential:
        """Persist internal JSON through the encrypted credential vault."""
        service = self.service_repo.create_internal_provider_secret_service(
            organization_id=organization_id, provider=provider
        )
        return self.credentials.create_internal_provider_secret(
            organization_id=organization_id,
            user_id=user_id,
            service=service,
            name=name,
            encrypted_value=encrypt_value(json.dumps(value)),
            created_by=created_by,
        )

    def get_provider_secret(
        self,
        credential_id: uuid.UUID,
        *,
        organization_id: uuid.UUID,
        user_id: int | None,
        provider: str,
        account_id: uuid.UUID,
    ) -> dict:
        """Decrypt a secret only after validating its account/scope binding."""
        credential = self.credentials.get_internal_provider_secret(
            credential_id,
            organization_id=organization_id,
            user_id=user_id,
            provider=provider,
            account_id=account_id,
        )
        if credential is None:
            raise NotFoundError("Credential", str(credential_id))
        return self._decode_provider_secret(credential.encrypted_value)

    def get_provider_secrets(
        self,
        *,
        organization_id: uuid.UUID,
        user_id: int,
        account_ids: list[uuid.UUID],
    ) -> dict[uuid.UUID, dict]:
        """Decrypt visible, live-bound account secrets in one repository read.

        Missing or invalid bindings are omitted; callers must reject any missing
        account they expected to have a secret.
        """
        return {
            account_id: self._decode_provider_secret(value)
            for account_id, value in self.credentials.get_bound_provider_secrets(
                organization_id=organization_id,
                user_id=user_id,
                account_ids=account_ids,
            ).items()
        }

    @staticmethod
    def _decode_provider_secret(encrypted_value: str) -> dict:
        """Decode provider JSON with the same fallback for single and batch reads."""
        try:
            value = json.loads(decrypt_value(encrypted_value))
        except (TypeError, ValueError):
            return {}
        return value if isinstance(value, dict) else {}

    def reassign_provider_secret(
        self,
        credential_id: uuid.UUID,
        *,
        organization_id: uuid.UUID,
        previous_user_id: int | None,
        user_id: int | None,
        provider: str,
        account_id: uuid.UUID,
    ) -> bool:
        """Move secret ownership to match a provider account's updated scope."""
        return self.credentials.reassign_internal_provider_secret(
            credential_id,
            organization_id=organization_id,
            previous_user_id=previous_user_id,
            user_id=user_id,
            provider=provider,
            account_id=account_id,
        )

    def update_provider_secret(
        self,
        credential_id: uuid.UUID,
        value: dict,
        *,
        organization_id: uuid.UUID,
        user_id: int | None,
        provider: str,
        account_id: uuid.UUID,
    ) -> bool:
        """Replace encrypted data only for its live account/scope binding."""
        return self.credentials.update_internal_provider_secret(
            credential_id,
            encrypt_value(json.dumps(value)),
            organization_id=organization_id,
            user_id=user_id,
            provider=provider,
            account_id=account_id,
        )

    def delete_provider_secret(
        self,
        credential_id: uuid.UUID,
        *,
        organization_id: uuid.UUID,
        user_id: int | None,
        provider: str,
        account_id: uuid.UUID,
    ) -> None:
        """Remove one internal secret through its live account binding."""
        self.credentials.delete_internal_provider_secret(
            credential_id,
            organization_id=organization_id,
            user_id=user_id,
            provider=provider,
            account_id=account_id,
        )
