"""Business logic for named, organization-context provider accounts.

The account repository owns transactions, admission fencing and commit hooks;
this service owns visibility, credential policy, selection and revocation.

Workspace invariant: the Claude Agent and Codex engines run inside the member's
workspace, where every process can read their credentials. Only the caller's own
personal accounts may enter a workspace; organization-shared secrets stay on the
server and serve the OpenCuria engine only.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from typing import Any

from apps.accounts.models import User
from apps.credentials.domain import ProviderSecretBinding, ProviderSecretScope
from apps.credentials.models import Credential
from apps.credentials.services.provider_secrets import ProviderSecretService
from apps.harness.models.provider_accounts import ProviderConnection
from apps.harness.repositories.provider_accounts import ProviderAccountRepository
from apps.harness.repositories.provider_turns import ProviderTurnRepository
from apps.organizations.services.organizations import OrganizationService
from common.exceptions import AuthenticationError, NotFoundError

from .events import notify_account_revoked
from .validation import (
    CLAUDE_AGENT,
    CONFIG_FIELDS,
    SECRET_FIELDS,
    SUPPORTED_PROVIDERS,
    validate_credentials,
)

#: Providers whose accounts only ever run inside a workspace; never shareable.
WORKSPACE_ONLY_PROVIDERS = frozenset({CLAUDE_AGENT})
WORKSPACE_ACCOUNT_REQUIRED = (
    "Claude Agent and Codex run inside your workspace, so they need a personal "
    "account. Shared organization accounts only work with the OpenCuria engine."
)


class WorkspaceAccountRequiredError(AuthenticationError):
    """A workspace engine was asked to use a shared or foreign account."""

    def __init__(self) -> None:
        super().__init__(WORKSPACE_ACCOUNT_REQUIRED)


@dataclass(frozen=True)
class _LabelScope:
    """Where an account label must be unique: per owner and provider."""

    organization_id: uuid.UUID
    user_id: int
    provider: str
    owner_id: int | None


@dataclass(frozen=True)
class _AccountWrite:
    """One validated account write; ``owner_id`` None means organization-shared."""

    organization_id: uuid.UUID
    user: User
    provider: str
    label: str
    owner_id: int | None
    config: dict[str, Any]
    secrets: dict[str, Any]


class ProviderAccountService:
    """Manage provider account lifecycle, visibility, secrets, and selection."""

    def __init__(
        self, repository: type[ProviderAccountRepository] | None = None
    ) -> None:
        self.repository = repository or ProviderAccountRepository
        self.secret_service = ProviderSecretService()
        self.organizations = OrganizationService()

    @staticmethod
    def _provider(provider: str) -> str:
        cleaned = (provider or "").strip().lower()
        if cleaned not in SUPPORTED_PROVIDERS:
            raise ValueError(f"Unsupported provider '{cleaned}'")
        return cleaned

    @staticmethod
    def parse_account_id(account_id: uuid.UUID | str) -> uuid.UUID:
        """Parse an account ID; malformed IDs are reported as a missing account."""
        try:
            return uuid.UUID(str(account_id))
        except (TypeError, ValueError, AttributeError):
            raise NotFoundError("ProviderAccount", str(account_id)) from None

    @staticmethod
    def _assert_secret_binding(account: ProviderConnection) -> None:
        """Reject malformed or cross-account internal credential references."""
        if account.credential_id is None:
            return
        credential = account.credential
        if credential is None:
            raise NotFoundError("ProviderAccount", str(account.id))
        service = credential.service
        service_matches = (
            service.credential_type == "provider_secret"
            and service.organization_id == account.organization_id
            and service.slug == f"provider-account-{account.provider}"
        )
        owner_org_id = account.organization_id if account.user_id is None else None
        owner_matches = (
            credential.organization_id == owner_org_id
            and credential.user_id == account.user_id
        )
        if not (service_matches and owner_matches):
            raise NotFoundError("ProviderAccount", str(account.id))

    def _visible_account(
        self,
        organization_id: uuid.UUID,
        user_id: int,
        account_id: uuid.UUID | str,
        *,
        manage: bool = False,
    ) -> ProviderConnection:
        parsed_id = self.parse_account_id(account_id)
        account = self.repository.get_visible(
            organization_id, user_id, parsed_id, lock=False
        )
        if account is None:
            raise NotFoundError("ProviderAccount", str(account_id))
        if manage:
            membership = self.organizations.require_active_membership(
                user_id, organization_id
            )
            if account.user_id is None and membership.role != "admin":
                raise AuthenticationError(
                    "Only org admins can manage shared provider accounts"
                )
            if account.user_id is not None and account.user_id != user_id:
                raise NotFoundError("ProviderAccount", str(account_id))
        return account

    def account_records(
        self, account_ids: list[uuid.UUID]
    ) -> dict[uuid.UUID, ProviderConnection]:
        """Return accounts by ID, including revoked and out-of-scope records.

        Turn admission needs the full state to tell its error cases apart; the
        caller holds the provider-turn admission fence while validating them.
        """
        return {row.id: row for row in self.repository.list_by_ids(account_ids)}

    def get_account(
        self,
        organization_id: uuid.UUID,
        user_id: int,
        account_id: uuid.UUID | str,
        *,
        manage: bool = False,
    ) -> ProviderConnection:
        """Get a visible account, optionally verifying mutation permissions."""
        self.organizations.require_active_membership(user_id, organization_id)
        return self._visible_account(
            organization_id, user_id, account_id, manage=manage
        )

    def list_accounts(
        self, organization_id: uuid.UUID, user_id: int, provider: str | None = None
    ) -> list[dict[str, Any]]:
        """Return safe account metadata visible to the requesting member."""
        provider_filter = self._provider(provider) if provider is not None else None
        with self.repository.account_transaction():
            membership = self.organizations.require_active_membership(
                user_id, organization_id, lock=True
            )
            accounts = self.repository.list_visible(organization_id, user_id)
            selected = self._selected_accounts_locked(
                organization_id, user_id, accounts
            )
            if provider_filter is not None:
                accounts = [row for row in accounts if row.provider == provider_filter]
            for account in accounts:
                self._assert_secret_binding(account)
            secrets = self.secret_service.get_provider_secrets(
                organization_id=organization_id,
                user_id=user_id,
                account_ids=[row.id for row in accounts if row.credential_id],
            )
            result: list[dict[str, Any]] = []
            for account in accounts:
                if account.credential_id and account.id not in secrets:
                    raise NotFoundError("Credential", str(account.credential_id))
                secret = secrets.get(account.id, {})
                config = dict(account.config or {})
                selected_account = selected.get(account.provider)
                result.append(
                    {
                        "id": str(account.id),
                        "provider": account.provider,
                        "label": account.label,
                        "scope": account.scope,
                        "connected": account.credential_id is not None,
                        "is_active": bool(
                            selected_account is not None
                            and selected_account.id == account.id
                        ),
                        "can_manage": account.user_id == user_id
                        or membership.role == "admin",
                        "base_url": config.get("base_url", ""),
                        "api_key_hint": self._hint_secret(secret),
                        "account_id": secret.get("account_id", ""),
                        "region": config.get("region", ""),
                        "auth_method": config.get("auth_method", "")
                        or (
                            "bearer"
                            if secret.get("bearer_token")
                            else "access_keys"
                            if secret.get("access_key_id")
                            and secret.get("secret_access_key")
                            else ""
                        ),
                        "models": list(config.get("models", []) or []),
                        "auth_type": config.get("auth_type", ""),
                        "created_at": account.created_at,
                        "updated_at": account.updated_at,
                    }
                )
            return result

    def save_account(
        self,
        *,
        organization_id: uuid.UUID,
        user: User,
        provider: str,
        payload: dict[str, Any],
        account_id: uuid.UUID | str | None = None,
    ) -> ProviderConnection:
        """Create/update an account under the admission fence and current ACL."""
        user_id = user.id
        provider = self._provider(provider)
        parsed_id = (
            self.parse_account_id(account_id) if account_id is not None else None
        )
        if "shared" in payload and not isinstance(payload["shared"], bool):
            raise ValueError("shared must be a boolean")

        with self.repository.account_transaction():
            membership = self.organizations.require_active_membership(
                user_id, organization_id, lock=True
            )
            existing = self._existing_for_save(
                organization_id, user_id, provider, parsed_id
            )
            owner_id = self._owner_for_save(
                provider,
                payload,
                existing,
                user_id,
                is_admin=membership.role == "admin",
            )
            old_secret = self.get_credentials(existing) if existing else {}
            label = self._unique_label(
                _LabelScope(organization_id, user_id, provider, owner_id),
                payload,
                existing,
            )
            config = self._merged_config(provider, payload, existing)
            secrets = self._merged_secrets(provider, payload, old_secret)
            validate_credentials(provider, payload, existing, config, secrets)
            write = _AccountWrite(
                organization_id=organization_id,
                user=user,
                provider=provider,
                label=label,
                owner_id=owner_id,
                config=config,
                secrets=secrets,
            )
            if existing is None:
                return self._create_account(write)
            return self._update_account(existing, write, old_secret)

    def _existing_for_save(
        self,
        organization_id: uuid.UUID,
        user_id: int,
        provider: str,
        account_id: uuid.UUID | None,
    ) -> ProviderConnection | None:
        """Lock the visible account an update targets (None for a create)."""
        if account_id is None:
            return None
        existing = self.repository.get_visible(
            organization_id, user_id, account_id, lock=True
        )
        if existing is None or existing.provider != provider:
            raise NotFoundError("ProviderAccount", str(account_id))
        return existing

    @staticmethod
    def _owner_for_save(
        provider: str,
        payload: dict[str, Any],
        existing: ProviderConnection | None,
        user_id: int,
        *,
        is_admin: bool,
    ) -> int | None:
        """Return the owning user ID after the write, None for a shared account."""
        if "shared" in payload:
            requested_shared = bool(payload["shared"])
        else:
            requested_shared = existing is not None and existing.user_id is None
        if existing is not None and existing.user_id is None and not is_admin:
            raise AuthenticationError(
                "Only org admins can manage shared provider accounts"
            )
        if existing is not None and existing.user_id not in (None, user_id):
            raise NotFoundError("ProviderAccount", str(existing.id))
        if requested_shared and not is_admin:
            raise AuthenticationError("Only org admins can share provider accounts")
        if requested_shared and provider in WORKSPACE_ONLY_PROVIDERS:
            raise ValueError(
                "Claude Agent accounts are personal: the token runs inside "
                "the member's workspace"
            )
        return None if requested_shared else user_id

    def _unique_label(
        self,
        scope: _LabelScope,
        payload: dict[str, Any],
        existing: ProviderConnection | None,
    ) -> str:
        """Return the account label, unique per owner and provider."""
        label = str(
            payload.get("label") or (existing.label if existing else "") or ""
        ).strip()
        if not label:
            label = scope.provider.replace("-", " ").title()
        if len(label) > 255:
            raise ValueError("label must be at most 255 characters")
        existing_id = existing.id if existing else None
        if any(
            row.id != existing_id
            and row.user_id == scope.owner_id
            and row.label.casefold() == label.casefold()
            for row in self.repository.list_visible(
                scope.organization_id, scope.user_id, scope.provider
            )
        ):
            raise ValueError("An account with this label already exists")
        return label

    @staticmethod
    def _merged_config(
        provider: str, payload: dict[str, Any], existing: ProviderConnection | None
    ) -> dict[str, Any]:
        """Apply the payload's non-secret settings over the stored ones.

        On an update a blank string keeps the stored value.
        """
        config = dict(existing.config or {}) if existing else {}
        for key in CONFIG_FIELDS[provider]:
            value = payload.get(key)
            if value is None:
                continue
            if isinstance(value, str):
                value = value.strip()
                if not value and existing is not None:
                    continue
            config[key] = value
        return config

    @staticmethod
    def _merged_secrets(
        provider: str, payload: dict[str, Any], old_secret: dict[str, Any]
    ) -> dict[str, Any]:
        """Apply the payload's non-blank secret fields over the stored secret."""
        secrets = dict(old_secret)
        for key in SECRET_FIELDS[provider]:
            value = payload.get(key)
            if value is None:
                continue
            value = value.strip() if isinstance(value, str) else value
            if value != "":
                secrets[key] = value
        return secrets

    def _create_secret(self, write: _AccountWrite) -> Credential:
        return self.secret_service.create_provider_secret(
            ProviderSecretScope(write.organization_id, write.owner_id, write.provider),
            name=write.label,
            value=write.secrets,
            created_by=write.user,
        )

    def _create_account(self, write: _AccountWrite) -> ProviderConnection:
        credential = self._create_secret(write)
        account = self.repository.create(
            organization_id=write.organization_id,
            user_id=write.owner_id,
            provider=write.provider,
            label=write.label,
            credential_id=credential.id,
            config=write.config,
        )
        self._selected_accounts_locked(
            write.organization_id,
            write.user.id,
            self.repository.list_visible(write.organization_id, write.user.id),
        )
        return account

    def _update_account(
        self,
        existing: ProviderConnection,
        write: _AccountWrite,
        old_secret: dict[str, Any],
    ) -> ProviderConnection:
        old_user_id = existing.user_id
        scope_changed = old_user_id != write.owner_id
        unshared = scope_changed and old_user_id is None
        if unshared:
            self._revoke_account(existing.id, allowed_user_id=write.user.id)
        credential_id = existing.credential_id
        had_credential = credential_id is not None
        if credential_id is None:
            credential_id = self._create_secret(write).id
        elif scope_changed and not self.secret_service.reassign_provider_secret(
            # Reassign while the account still has its old scope: the
            # repository validates the secret against that live binding.
            # The account and secret changes commit together under the
            # admission fence, so no reader observes the intermediate state.
            credential_id,
            ProviderSecretBinding(
                write.organization_id, old_user_id, write.provider, existing.id
            ),
            user_id=write.owner_id,
        ):
            raise NotFoundError("ProviderAccount", str(existing.id))
        account = self.repository.update(
            existing,
            label=write.label,
            credential_id=credential_id,
            config=write.config,
            user_id=write.owner_id,
        )
        if (
            had_credential
            and write.secrets != old_secret
            and not self.secret_service.update_provider_secret(
                credential_id,
                write.secrets,
                ProviderSecretBinding(
                    write.organization_id, write.owner_id, write.provider, account.id
                ),
            )
        ):
            raise NotFoundError("ProviderAccount", str(account.id))
        if unshared:
            self.repository.clear_selections_for_others(account.id, write.user.id)
            self.repository.after_commit(lambda: notify_account_revoked(account.id))
        return account

    def delete_account(
        self, organization_id: uuid.UUID, user_id: int, account_id: uuid.UUID | str
    ) -> None:
        """Soft-delete after canceling dependents within the shared fence."""
        parsed_id = self.parse_account_id(account_id)
        with self.repository.account_transaction():
            membership = self.organizations.require_active_membership(
                user_id, organization_id, lock=True
            )
            account = self.repository.get_visible(
                organization_id, user_id, parsed_id, lock=True
            )
            if account is None:
                raise NotFoundError("ProviderAccount", str(account_id))
            if account.user_id is None and membership.role != "admin":
                raise AuthenticationError(
                    "Only org admins can manage shared provider accounts"
                )
            self._revoke_account(account.id)
            if account.credential_id:
                self.secret_service.delete_provider_secret(
                    account.credential_id,
                    ProviderSecretBinding(
                        organization_id, account.user_id, account.provider, account.id
                    ),
                )
            self.repository.clear_selections(account.id)
            self.repository.soft_delete(account)
            self.repository.after_commit(lambda: notify_account_revoked(account.id))

    def select_account(
        self,
        organization_id: uuid.UUID,
        user_id: int,
        provider: str,
        account_id: uuid.UUID | str | None,
    ) -> None:
        """Select a visible account or persist explicit no-account."""
        provider = self._provider(provider)
        selected_id = (
            self.parse_account_id(account_id) if account_id is not None else None
        )
        with self.repository.account_transaction():
            self.organizations.require_active_membership(
                user_id, organization_id, lock=True
            )
            if selected_id is not None:
                account = self.repository.get_visible(
                    organization_id, user_id, selected_id, lock=True
                )
                if account is None or account.provider != provider:
                    raise NotFoundError("ProviderAccount", str(account_id))
            self.repository.set_selection(
                organization_id, user_id, provider, selected_id
            )

    def selected_accounts(
        self, organization_id: uuid.UUID, user_id: int
    ) -> dict[str, ProviderConnection]:
        """Return selected accounts, initializing only absent selection rows."""
        with self.repository.account_transaction():
            self.organizations.require_active_membership(
                user_id, organization_id, lock=True
            )
            return self._selected_accounts_locked(
                organization_id,
                user_id,
                self.repository.list_visible(organization_id, user_id),
            )

    def _selected_accounts_locked(
        self,
        organization_id: uuid.UUID,
        user_id: int,
        accounts: list[ProviderConnection],
    ) -> dict[str, ProviderConnection]:
        """Resolve selections while the account/turn mutex is held."""
        by_provider: dict[str, list[ProviderConnection]] = {
            provider: [] for provider in SUPPORTED_PROVIDERS
        }
        for account in accounts:
            by_provider.setdefault(account.provider, []).append(account)
        selections = {
            row.provider: row
            for row in self.repository.list_selections(organization_id, user_id)
        }
        selected: dict[str, ProviderConnection] = {}
        for provider in SUPPORTED_PROVIDERS:
            selection = selections.get(provider)
            if selection is None:
                rows = by_provider.get(provider, [])
                initial = rows[0] if rows else None
                if initial is not None:
                    winner = self.repository.initialize_selection(
                        organization_id, user_id, provider, initial.id
                    )
                    chosen = next(
                        (row for row in rows if row.id == winner.account_id), None
                    )
                    if chosen is not None:
                        selected[provider] = chosen
                continue
            if selection.account_id is None:
                continue
            account = next(
                (
                    row
                    for row in by_provider.get(provider, [])
                    if row.id == selection.account_id
                ),
                None,
            )
            if account is not None:
                selected[provider] = account
        return selected

    @staticmethod
    def usable_in_workspace(account: ProviderConnection | None, user_id: int) -> bool:
        """Return whether *account*'s secret may enter *user_id*'s workspace."""
        return (
            account is not None
            and account.user_id is not None
            and account.user_id == user_id
        )

    @classmethod
    def require_workspace_account(
        cls, account: ProviderConnection | None, user_id: int
    ) -> None:
        """Reject accounts other than the caller's own personal ones."""
        if not cls.usable_in_workspace(account, user_id):
            raise WorkspaceAccountRequiredError()

    def get_workspace_credentials(
        self, account: ProviderConnection, user_id: int
    ) -> dict[str, Any]:
        """Read a secret that will be placed inside *user_id*'s workspace."""
        self.require_workspace_account(account, user_id)
        return self.get_credentials(account)

    def get_credentials(self, account: ProviderConnection) -> dict[str, Any]:
        """Read a secret only after validating the live account binding."""
        if account.credential_id is None:
            return {}
        self._assert_secret_binding(account)
        return self.secret_service.get_provider_secret(
            account.credential_id, _secret_binding(account)
        )

    def update_credentials(
        self, account_id: uuid.UUID | str, credentials: dict[str, Any]
    ) -> None:
        """Persist refresh by exact ID, serializing merge with metadata writes."""
        parsed_id = self.parse_account_id(account_id)
        with self.repository.account_transaction():
            account = self.repository.get_by_id(parsed_id, lock=True)
            if account is None or account.credential_id is None:
                raise NotFoundError("ProviderAccount", str(account_id))
            current = self.get_credentials(account)
            provider = self._provider(account.provider)
            for key in SECRET_FIELDS[provider]:
                value = credentials.get(key)
                if value is not None and value != "":
                    current[key] = value
            if not self.secret_service.update_provider_secret(
                account.credential_id,
                current,
                ProviderSecretBinding(
                    account.organization_id, account.user_id, provider, account.id
                ),
            ):
                raise NotFoundError("ProviderAccount", str(account_id))

    @staticmethod
    def _hint_secret(credentials: dict[str, Any]) -> str:
        candidates = ("api_key", "bearer_token", "access", "token", "secret_access_key")
        secret = next(
            (str(credentials[key]) for key in candidates if credentials.get(key)), ""
        )
        if not secret:
            return ""
        # A suffix is not a mask when the whole key fits inside four chars.
        return f"••••{secret[-4:]}" if len(secret) > 4 else "••••"

    @staticmethod
    def _revoke_account(
        account_id: uuid.UUID, allowed_user_id: int | None = None
    ) -> None:
        """Revoke affected active turns in the caller's DB transaction."""
        ProviderTurnRepository.revoke_account(
            account_id, allowed_user_id=allowed_user_id
        )


def _secret_binding(account: ProviderConnection) -> ProviderSecretBinding:
    """Return the live binding of the account's internal secret."""
    return ProviderSecretBinding(
        account.organization_id, account.user_id, account.provider, account.id
    )
