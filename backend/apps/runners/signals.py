"""Credential deletion guard for credentials that workspace plugins require."""

from __future__ import annotations

from apps.credentials.models import Credential
from apps.credentials.services.deletion_guards import credential_deletion_requested
from apps.plugins.schemas import CredentialRemovalGap

from .services.workspace_configuration import WorkspaceConfigurationService


def block_deleting_required_plugin_credentials(
    *, credential: Credential, **_signal: object
) -> list[CredentialRemovalGap]:
    """Report effective workspace plugins that still require *credential*."""
    return WorkspaceConfigurationService().credential_deletion_blockers(credential)


def connect() -> None:
    """Guard credential deletions with the plugin requirements of workspaces."""
    credential_deletion_requested.connect(block_deleting_required_plugin_credentials)
