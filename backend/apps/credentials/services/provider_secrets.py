"""Encrypted JSON secrets of provider accounts, bound to their account and scope."""

from __future__ import annotations

import json
import uuid
from collections.abc import Mapping

from pydantic import JsonValue, TypeAdapter

from apps.accounts.models import User
from apps.credentials.domain import ProviderSecretBinding, ProviderSecretScope
from apps.credentials.models import Credential
from apps.credentials.repositories.credentials import (
    CredentialRepository,
    CredentialServiceRepository,
)
from common.exceptions import NotFoundError
from common.utils import decrypt_value, encrypt_value

#: The decrypted JSON object of one provider account.
ProviderSecret = dict[str, JsonValue]
_SECRET = TypeAdapter(ProviderSecret)


class ProviderSecretService:
    """Store provider account secrets as internal, never-attachable credentials.

    Every read and write after creation names the secret's live binding: the
    provider account and the scope it currently has.
    """

    def __init__(self) -> None:
        self.credentials = CredentialRepository
        self.service_repo = CredentialServiceRepository

    def create_provider_secret(
        self,
        scope: ProviderSecretScope,
        *,
        name: str,
        value: Mapping[str, object],
        created_by: User | None = None,
    ) -> Credential:
        """Persist internal JSON through the encrypted credential vault."""
        service = self.service_repo.create_internal_provider_secret_service(
            organization_id=scope.organization_id, provider=scope.provider
        )
        return self.credentials.create_internal_provider_secret(
            scope,
            service=service,
            name=name,
            encrypted_value=encrypt_value(json.dumps(value)),
            created_by=created_by,
        )

    def get_provider_secret(
        self, credential_id: uuid.UUID, binding: ProviderSecretBinding
    ) -> ProviderSecret:
        """Decrypt a secret only after validating its account/scope binding."""
        credential = self.credentials.get_internal_provider_secret(
            credential_id, binding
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
    ) -> dict[uuid.UUID, ProviderSecret]:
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
    def _decode_provider_secret(encrypted_value: str) -> ProviderSecret:
        """Decode provider JSON with the same fallback for single and batch reads.

        Anything but a JSON object decodes to an empty secret.
        """
        try:
            return _SECRET.validate_json(decrypt_value(encrypted_value))
        except (TypeError, ValueError):
            return {}

    def reassign_provider_secret(
        self,
        credential_id: uuid.UUID,
        binding: ProviderSecretBinding,
        *,
        user_id: int | None,
    ) -> bool:
        """Move a secret to the provider account's new scope (*user_id*).

        *binding* is the account's binding before the change.
        """
        return self.credentials.reassign_internal_provider_secret(
            credential_id, binding, user_id=user_id
        )

    def update_provider_secret(
        self,
        credential_id: uuid.UUID,
        value: Mapping[str, object],
        binding: ProviderSecretBinding,
    ) -> bool:
        """Replace encrypted data only for its live account/scope binding."""
        return self.credentials.update_internal_provider_secret(
            credential_id, encrypt_value(json.dumps(value)), binding
        )

    def delete_provider_secret(
        self, credential_id: uuid.UUID, binding: ProviderSecretBinding
    ) -> None:
        """Remove one internal secret through its live account binding."""
        self.credentials.delete_internal_provider_secret(credential_id, binding)
