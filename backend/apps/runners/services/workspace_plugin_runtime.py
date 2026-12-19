"""Workspace plugin runtime for live work owned by other contexts.

Workspaces compose plugins: this service loads the workspace (owner and
organization) and lets the plugins context build the effective
snapshot and resolve its credentials. The harness prepares each run here
instead of reading workspace persistence or composing plugin runtime itself.
"""

from __future__ import annotations

import uuid

from apps.plugins.services.runtime import (
    prepare_workspace_runtime,
    workspace_plugin_fingerprint,
)
from apps.plugins.services.runtime_snapshot import PreparedPluginRuntime
from apps.plugins.services.setups import PluginSetupService, SetupJob, SetupStatus
from apps.runners.repositories.workspaces import WorkspaceRepository
from apps.runners.services.workspace_logins import WorkspaceLoginService
from common.exceptions import NotFoundError
from common.workspace_lifecycle import WorkspaceStatus


class WorkspacePluginRuntimeService:
    """Prepare the effective plugins of a workspace for one run."""

    def __init__(self, *, workspaces: type[WorkspaceRepository] | None = None) -> None:
        """Inject the workspace repository without constructing runner execution."""
        self.workspaces = workspaces or WorkspaceRepository

    def prepare(
        self, workspace_id: uuid.UUID, organization_id: uuid.UUID
    ) -> PreparedPluginRuntime:
        """Return the workspace's prepared plugin runtime in *organization_id*.

        Runs in the sync ORM context. A missing workspace or one owned by
        another organization fails closed with ``PluginCredentialConfigError``.
        """
        workspace = self.workspaces.get_by_id(workspace_id)
        return prepare_workspace_runtime(workspace=workspace, org_id=organization_id)

    def browser_logins(self, workspace_id: uuid.UUID) -> bool:
        """Whether website logins are attached, so the run offers ``browser_login``."""
        return WorkspaceLoginService(workspaces=self.workspaces).has_logins(
            workspace_id
        )

    def fingerprint(self, workspace_id: uuid.UUID) -> str:
        """Return a cheap marker that changes when the workspace's plugins do.

        Running agents compare it between steps to pick up plugins enabled,
        disabled or edited mid-run (see ``apps.harness.mcp_client.reload``).
        """
        return workspace_plugin_fingerprint(workspace_id=workspace_id)

    # -- Plugin setup -----------------------------------------------------------

    def request_setups(
        self, workspace_id: uuid.UUID, organization_id: uuid.UUID
    ) -> set[uuid.UUID]:
        """Queue the setups a chat start finds not ready; return their plugins."""
        workspace = self.workspaces.get_by_id(workspace_id)
        if workspace is None:
            return set()
        return {
            job.plugin_id
            for job in PluginSetupService().request(workspace, organization_id)
        }

    def setups_settled(
        self, workspace_id: uuid.UUID, plugin_ids: set[uuid.UUID]
    ) -> bool:
        """Whether the setups of *plugin_ids* finished (either way)."""
        return PluginSetupService().settled(workspace_id, plugin_ids)

    def setup_job(
        self, workspace_id: uuid.UUID, plugin_id: uuid.UUID
    ) -> tuple[SetupJob | None, bool]:
        """Return a due setup's job and whether its workspace is running.

        A setup the workspace no longer needs is dropped (no job).
        """
        workspace = self.workspaces.get_by_id(workspace_id)
        if workspace is None:
            return None, False
        service = PluginSetupService()
        job = service.job(workspace, workspace.organization_id, plugin_id)
        if job is None:
            service.drop(workspace_id, plugin_id)
        return job, workspace.status == WorkspaceStatus.RUNNING.value

    def setup_status(
        self, workspace: object, organization_id: uuid.UUID
    ) -> list[SetupStatus]:
        """Return the setup state of every plugin that needs one in *workspace*."""
        return PluginSetupService().status(workspace, organization_id)

    def rerun_setup(
        self, workspace: object, organization_id: uuid.UUID, plugin_id: uuid.UUID
    ) -> None:
        """Run a plugin's setup in *workspace* again.

        Raises:
            NotFoundError: When the plugin needs no setup there.
        """
        if not PluginSetupService().request(
            workspace, organization_id, plugin_ids={plugin_id}, force=True
        ):
            raise NotFoundError("Plugin setup", str(plugin_id))
