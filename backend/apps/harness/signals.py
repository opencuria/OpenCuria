"""Revocation hooks for deleted provider-account owners and memberships."""

from __future__ import annotations

from django.contrib.auth import get_user_model
from django.db.models import Model
from django.db.models.signals import pre_delete
from django.dispatch import receiver

from apps.harness.provider_turns.revocation import (
    revoke_deleted_owner_turns,
    revoke_removed_member_turns,
)
from apps.organizations.models import Membership


@receiver(pre_delete, sender=get_user_model())
def revoke_user_provider_accounts(
    sender: object, instance: Model, using: str, **kwargs: object
) -> None:
    """Fence account-owner deletion and revoke dependent turns."""
    revoke_deleted_owner_turns(instance.pk, using=using)


@receiver(pre_delete, sender=Membership)
def revoke_shared_accounts_on_membership_delete(
    sender: object, instance: Membership, using: str, **kwargs: object
) -> None:
    """Cancel the member's org answers when membership access is removed."""
    revoke_removed_member_turns(instance.organization_id, instance.user_id, using=using)
