"""Guard credentials that workspace plugins need, and end what memberships opened."""

from __future__ import annotations

from functools import partial

from django.db import transaction
from django.db.models.signals import post_delete

from apps.credentials.models import Credential
from apps.credentials.services.deletion_guards import credential_deletion_requested
from apps.organizations.models import Membership
from apps.plugins.schemas import CredentialRemovalGap
from common.session_watch import announce_ended_session

from .services.workspace_configuration import WorkspaceConfigurationService


def block_deleting_required_plugin_credentials(
    *, credential: Credential, **_signal: object
) -> list[CredentialRemovalGap]:
    """Report effective workspace plugins that still require *credential*."""
    return WorkspaceConfigurationService().credential_deletion_blockers(credential)


def close_connections_of_removed_member(
    *, instance: Membership, using: str, **_signal: object
) -> None:
    """Let a removed member's open connections read their access, once committed."""
    transaction.on_commit(
        partial(announce_ended_session, instance.user_id), using=using
    )


def connect() -> None:
    """Connect the credential guard and the end of a membership."""
    credential_deletion_requested.connect(block_deleting_required_plugin_credentials)
    post_delete.connect(close_connections_of_removed_member, sender=Membership)
