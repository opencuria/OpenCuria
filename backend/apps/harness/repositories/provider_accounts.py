"""ORM access for scoped provider accounts and their selections."""

from __future__ import annotations

import uuid
from collections.abc import Callable, Generator
from contextlib import contextmanager
from typing import Any, TypedDict, Unpack

from django.db import IntegrityError, transaction
from django.db.models import Q
from django.utils import timezone

from apps.harness.models.provider_accounts import ProviderConnection, ProviderSelection
from apps.harness.repositories.provider_turns import ProviderTurnRepository


class NewProviderAccount(TypedDict):
    """A provider account to create (all keys required)."""

    #: Owning organization (required).
    organization_id: uuid.UUID
    #: Owner; None shares the account org-wide (required).
    user_id: int | None
    #: Provider id (required).
    provider: str
    #: Display label (required).
    label: str
    #: Stored secret of the account, None if it has none (required).
    credential_id: uuid.UUID | None
    #: Provider settings such as a base URL (required).
    config: dict[str, Any]


class ProviderAccountRepository:
    """Persist accounts and selections, serializing account workflows."""

    @staticmethod
    @contextmanager
    def account_transaction() -> Generator[None]:
        """Hold admission's fence through account reads, policy and writes.

        Secrets, selections and dependent turn revocations share this atomic
        scope. Acquire the same mutex as provider-turn admission before any
        account or membership reads, on both SQLite and PostgreSQL.
        """
        with transaction.atomic():
            ProviderTurnRepository.lock_mutex()
            yield

    @staticmethod
    def after_commit(callback: Callable[[], None]) -> None:
        """Defer the service's effect until the outer transaction commits."""
        transaction.on_commit(callback)

    @staticmethod
    def get_by_id(
        account_id: uuid.UUID, *, lock: bool = False
    ) -> ProviderConnection | None:
        """Fetch a live account by durable ID for internal refresh persistence."""
        query = ProviderConnection.objects.filter(
            id=account_id, deleted_at__isnull=True
        ).select_related("credential", "credential__service")
        if lock:
            query = query.select_for_update(of=("self",))
        return query.first()

    @staticmethod
    def list_by_ids(account_ids: list[uuid.UUID]) -> list[ProviderConnection]:
        """Load accounts by ID, including revoked and out-of-scope records."""
        return list(ProviderConnection.objects.filter(id__in=account_ids))

    @staticmethod
    def list_visible(
        organization_id: uuid.UUID,
        user_id: int,
        provider: str | None = None,
    ) -> list[ProviderConnection]:
        """List organization accounts and the requesting user's own accounts."""
        query = ProviderConnection.objects.filter(
            organization_id=organization_id,
            deleted_at__isnull=True,
        ).filter(Q(user_id__isnull=True) | Q(user_id=user_id))
        if provider is not None:
            query = query.filter(provider=provider)
        return list(query.select_related("credential", "credential__service"))

    @staticmethod
    def get_visible(
        organization_id: uuid.UUID,
        user_id: int,
        account_id: uuid.UUID,
        *,
        lock: bool = False,
    ) -> ProviderConnection | None:
        """Fetch an account visible to one organization member."""
        query = (
            ProviderConnection.objects.filter(
                organization_id=organization_id,
                deleted_at__isnull=True,
            )
            .filter(Q(user_id__isnull=True) | Q(user_id=user_id))
            .select_related("credential", "credential__service")
            .filter(id=account_id)
        )
        if lock:
            query = query.select_for_update(of=("self",))
        return query.first()

    @staticmethod
    def create(**account: Unpack[NewProviderAccount]) -> ProviderConnection:
        """Create a provider account."""
        return ProviderConnection.objects.create(
            organization_id=account["organization_id"],
            user_id=account["user_id"],
            provider=account["provider"],
            label=account["label"],
            credential_id=account["credential_id"],
            config=account["config"],
        )

    @staticmethod
    def update(
        account: ProviderConnection,
        *,
        label: str,
        credential_id: uuid.UUID | None,
        config: dict[str, Any],
        user_id: int | None,
    ) -> ProviderConnection:
        """Persist mutable account metadata and ownership scope."""
        account.label = label
        account.credential_id = credential_id
        account.config = config
        account.user_id = user_id
        account.save(
            update_fields=["label", "credential", "config", "user", "updated_at"]
        )
        account.refresh_from_db()
        return account

    @staticmethod
    def clear_selections(account_id: uuid.UUID) -> None:
        """Explicitly revoke current selections without deleting their rows."""
        ProviderSelection.objects.filter(account_id=account_id).update(
            account=None, is_revoked=True, updated_at=timezone.now()
        )

    @staticmethod
    def clear_selections_for_others(account_id: uuid.UUID, user_id: int) -> None:
        """Clear selections for members who lose access when account is unshared."""
        ProviderSelection.objects.filter(account_id=account_id).exclude(
            user_id=user_id
        ).update(account=None, is_revoked=True, updated_at=timezone.now())

    @staticmethod
    def list_selections(
        organization_id: uuid.UUID,
        user_id: int,
    ) -> list[ProviderSelection]:
        """Read current selections together; absent differs from explicit None."""
        return list(
            ProviderSelection.objects.filter(
                organization_id=organization_id, user_id=user_id
            )
        )

    @staticmethod
    def set_selection(
        organization_id: uuid.UUID,
        user_id: int,
        provider: str,
        account_id: uuid.UUID | None,
    ) -> None:
        """Create or update a selection, including an explicit empty choice."""
        try:
            ProviderSelection.objects.update_or_create(
                organization_id=organization_id,
                user_id=user_id,
                provider=provider,
                defaults={"account_id": account_id, "is_revoked": False},
            )
        except IntegrityError:
            # Concurrent first access can race on the unique key. Retry as update.
            ProviderSelection.objects.filter(
                organization_id=organization_id,
                user_id=user_id,
                provider=provider,
            ).update(account_id=account_id, is_revoked=False, updated_at=timezone.now())

    @staticmethod
    def initialize_selection(
        organization_id: uuid.UUID,
        user_id: int,
        provider: str,
        account_id: uuid.UUID,
    ) -> ProviderSelection:
        """Initialize an absent selection only; explicit None is preserved."""
        row, _ = ProviderSelection.objects.get_or_create(
            organization_id=organization_id,
            user_id=user_id,
            provider=provider,
            defaults={"account_id": account_id},
        )
        return row

    @staticmethod
    def list_live_for_user(user_id: int) -> list[ProviderConnection]:
        """List personal live accounts for account-owner deletion revocation."""
        return list(
            ProviderConnection.objects.filter(
                user_id=user_id, deleted_at__isnull=True
            ).only("id")
        )

    @staticmethod
    def soft_delete(account: ProviderConnection) -> None:
        """Mark the account deleted and retain its historical identity."""
        account.deleted_at = timezone.now()
        account.credential = None
        account.save(update_fields=["deleted_at", "credential", "updated_at"])
