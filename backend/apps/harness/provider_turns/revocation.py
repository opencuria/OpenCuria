"""Revoke in-flight provider turns when an account owner or a membership goes.

Both run inside the deleting transaction (``pre_delete``); local run monitors
are woken only after it commits.
"""

from __future__ import annotations

import uuid

from django.db import transaction

from apps.harness.provider_accounts.events import notify_account_revoked
from apps.harness.repositories.provider_accounts import ProviderAccountRepository
from apps.harness.repositories.provider_turns import ProviderTurnRepository


def revoke_deleted_owner_turns(user_id: int, *, using: str) -> None:
    """Fence account-owner deletion and revoke dependent turns."""
    # Fence before enumerating accounts and even when the current set is empty:
    # otherwise an account/turn could be admitted after a stale empty read and
    # then be cascade-deleted without revoking its in-flight snapshot.
    ProviderTurnRepository.lock_mutex()
    account_ids = [
        row.id for row in ProviderAccountRepository.list_live_for_user(user_id)
    ]
    for account_id in account_ids:
        ProviderTurnRepository.revoke_account(account_id)
        _notify_after_commit(account_id, using)


def revoke_removed_member_turns(
    organization_id: uuid.UUID, user_id: int, *, using: str
) -> None:
    """Cancel the member's organization answers when membership access goes."""
    # A personal account remains owned after membership deletion, but a run
    # using it is still scoped to this organization and must stop. Revoke all
    # active turns in the organization, not only turns referencing shared rows.
    # This also fences admission against the membership removal transaction.
    for account_id in ProviderTurnRepository.revoke_member_turns(
        organization_id, user_id
    ):
        _notify_after_commit(account_id, using)


def _notify_after_commit(account_id: uuid.UUID, using: str) -> None:
    """Wake matching local monitors after the deletion transaction commits."""
    transaction.on_commit(lambda: notify_account_revoked(account_id), using=using)
