"""Which plugins are effective in a workspace, and the values of their settings.

An *effective* plugin is a core plugin the organization did not switch off,
or one enabled in the workspace that is a personal plugin of the workspace
owner or a catalog/organization plugin released for the organization
(``enabled`` + ``published``).
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass

from apps.credentials.domain import WorkspaceScope
from apps.plugins.models import Plugin
from apps.plugins.repositories.plugins import (
    OrgPluginActivationRepository,
    OrgPluginOptOutRepository,
    PluginRepository,
    WorkspacePluginActivationRepository,
)
from common.guest_os import normalize_guest_os


class PluginCredentialConfigError(ValueError):
    """Raised when effective plugin credentials are misconfigured.

    Subclasses :class:`ValueError` so the harness run fails with a clear
    ``error`` finish reason through the existing failure path.
    """


def verify_workspace_org(workspace: object, org_id: uuid.UUID) -> WorkspaceScope:
    """Return the workspace scope, failing closed on an organization mismatch.

    The workspace org is ``workspace.organization_id`` (the backend
    source of truth, loaded by the caller via the repository). A missing
    relation or a mismatch means the caller mixed tenants: refuse instead of
    leaking cross-org plugins or credentials.
    """
    scope = WorkspaceScope.of(workspace)
    if (
        scope is None
        or scope.organization_id is None
        or str(scope.organization_id) != str(org_id)
    ):
        raise PluginCredentialConfigError(
            "Workspace organization mismatch; refusing plugin resolution."
        )
    return scope


@dataclass(frozen=True)
class WorkspaceSystem:
    """What a workspace's system is: its guest OS and the image it runs.

    A plugin setup is done for one system; a reset or an image update
    replaces it.
    """

    guest_os: str
    image_id: str

    @classmethod
    def of(cls, workspace: object) -> WorkspaceSystem:
        """Read the guest OS and image of a workspace (the runners model)."""
        guest: object = getattr(workspace, "guest_os", None)
        image: object = getattr(workspace, "base_image_instance_id", None)
        return cls(
            guest_os=normalize_guest_os(guest if isinstance(guest, str) else None),
            image_id="" if image is None else str(image),
        )


def effective_plugins(scope: WorkspaceScope, org_id: uuid.UUID) -> list[Plugin]:
    """Return the plugins effective in the workspace for its owner.

    Core plugins need no release or workspace opt-in; the organization may
    switch them off. All others must be enabled in the workspace and be the
    owner's personal plugins or released for the organization.
    """
    owner_id = scope.owner_id
    visible = [
        plugin
        for plugin in PluginRepository.list_visible(
            scope.organization_id or org_id, owner_id, core=True
        )
        if plugin.owner_id is not None or (plugin.enabled and plugin.published)
    ]
    if not visible:
        return []
    org_enabled = OrgPluginActivationRepository.enabled_plugin_ids(org_id)
    opted_out = OrgPluginOptOutRepository.plugin_ids(org_id)
    ws_enabled = WorkspacePluginActivationRepository.enabled_plugin_ids(scope.id)
    return [
        p
        for p in visible
        if (p.is_core and p.id not in opted_out)
        or (
            not p.is_core
            and p.id in ws_enabled
            and (p.id in org_enabled or (owner_id and p.owner_id == owner_id))
        )
    ]
