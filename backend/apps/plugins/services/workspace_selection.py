"""Plugins a workspace may enable, its selection and missing credentials."""

from __future__ import annotations

import uuid
from collections import defaultdict

from apps.accounts.models import User
from apps.credentials.domain import WorkspaceScope
from apps.credentials.models import Credential
from apps.credentials.oauth.tokens import oauth_credential_status
from apps.credentials.services.credentials import CredentialSvc
from apps.plugins.models import SCOPE_BUILTIN, Plugin, PluginMcpServer
from apps.plugins.repositories.plugins import (
    OrgPluginActivationRepository,
    PluginCredentialRequirementRepository,
    PluginMcpServerRepository,
    PluginRepository,
    WorkspacePluginActivationRepository,
)
from apps.plugins.repositories.setups import WorkspacePluginSetupRepository
from apps.plugins.schemas import CredentialRemovalGap, PluginGap, WorkspacePluginView
from apps.plugins.services.credential_links import usable_credential
from apps.plugins.services.icons import icon_url
from common.exceptions import ConflictError, NotFoundError


class PluginSelectionError(ConflictError):
    """Workspace plugin selection conflict with safe missing-credential details."""

    def __init__(self, message: str, gaps: list[PluginGap]) -> None:
        super().__init__(message, code="missing_plugin_credentials")
        self.gaps = gaps


class WorkspacePluginService:
    """Read and replace workspace plugin selections and check their readiness."""

    def __init__(self) -> None:
        self.plugins = PluginRepository
        self.mcp_servers = PluginMcpServerRepository
        self.requirements = PluginCredentialRequirementRepository
        self.org_activations = OrgPluginActivationRepository
        self.workspace_activations = WorkspacePluginActivationRepository

    def workspace_plugin_ids(self, workspace_id: uuid.UUID) -> set[uuid.UUID]:
        """Return the plugin IDs selected for a workspace."""
        return self.workspace_activations.enabled_plugin_ids(workspace_id)

    def list_workspace_plugin_ids_many(
        self, workspace_ids: list[uuid.UUID]
    ) -> dict[uuid.UUID, list[uuid.UUID]]:
        """Return ordered stored selections for already-authorized workspaces."""
        return self.workspace_activations.list_plugin_ids_many(workspace_ids)

    def replace_workspace_selection(
        self,
        workspace_id: uuid.UUID,
        plugin_ids: list[uuid.UUID],
        *,
        enabled_by: User | None,
    ) -> None:
        """Persist an already-validated selection, deduplicating requested IDs.

        The workspace configuration service validates the final credential/plugin
        selection and holds its transaction and runner/workspace locks through
        this call, so both contexts' writes commit or roll back together.
        """
        before = self.workspace_activations.enabled_plugin_ids(workspace_id)
        selected = list(dict.fromkeys(plugin_ids))
        self.workspace_activations.replace_for_workspace(
            workspace_id, selected, enabled_by=enabled_by
        )
        # Newly enabled plugins set themselves up in the background right away.
        WorkspacePluginSetupRepository.request_enabled(
            workspace_id, [pid for pid in selected if pid not in before]
        )
        WorkspacePluginSetupRepository.delete_for(
            workspace_id, [pid for pid in before if pid not in set(selected)]
        )

    def _workspace_required_gaps(
        self,
        *,
        plugins: list[Plugin],
        credentials: list[Credential],
        owner_id: int | None,
        org_id: uuid.UUID,
    ) -> dict[uuid.UUID, list[PluginGap]]:
        """Batch dependency reads and apply fail-closed ownership checks once."""
        if not plugins:
            return {}
        plugins_by_id = {plugin.id: plugin for plugin in plugins}
        requirements = list(self.requirements.list_for_plugins(list(plugins_by_id)))
        oauth_plugin_ids = list(
            {
                requirement.plugin_id
                for requirement in requirements
                if requirement.required
                and requirement.credential_service.credential_type == "mcp_oauth"
            }
        )
        servers_by_requirement: dict[tuple[uuid.UUID, str], list[PluginMcpServer]] = (
            defaultdict(list)
        )
        for server in self.mcp_servers.list_oauth_for_plugins(oauth_plugin_ids):
            servers_by_requirement[
                (server.plugin_id, server.oauth_requirement_key)
            ].append(server)

        valid_by_service: dict[uuid.UUID, list[Credential]] = {}
        for credential in credentials:
            if usable_credential(
                credential,
                service_id=credential.service_id,
                owner_id=owner_id,
                org_id=org_id,
            ):
                valid_by_service.setdefault(credential.service_id, []).append(
                    credential
                )

        gaps: dict[uuid.UUID, list[PluginGap]] = {
            plugin_id: [] for plugin_id in plugins_by_id
        }
        for requirement in requirements:
            if not requirement.required:
                continue
            # The plugin's own credential wins over one attached to the workspace.
            linked = requirement.credential
            candidates = (
                [linked]
                if linked is not None
                and usable_credential(
                    linked,
                    service_id=requirement.credential_service_id,
                    owner_id=owner_id,
                    org_id=org_id,
                )
                else valid_by_service.get(requirement.credential_service_id, [])
            )
            ready = bool(candidates)
            if requirement.credential_service.credential_type == "mcp_oauth":
                servers = servers_by_requirement.get(
                    (requirement.plugin_id, requirement.key), []
                )
                ready = bool(servers) and all(
                    requirement.credential_service.oauth_server_url == server.url
                    and any(
                        candidate.oauth_server_url == server.url
                        and oauth_credential_status(candidate).connected
                        for candidate in candidates
                    )
                    for server in servers
                )
            if not ready:
                plugin = plugins_by_id[requirement.plugin_id]
                gaps[plugin.id].append(
                    PluginGap(
                        plugin_id=str(plugin.id),
                        plugin_name=plugin.name,
                        key=requirement.key,
                        service_id=str(requirement.credential_service_id),
                        service_name=requirement.credential_service.name,
                        credential_type=requirement.credential_service.credential_type,
                    )
                )
        return gaps

    def _available_for_owner(
        self,
        *,
        org_id: uuid.UUID,
        owner_id: int | None,
        visible: list[Plugin] | None = None,
    ) -> list[Plugin]:
        """Return the plugins a workspace of *owner_id* may enable, by name.

        Core plugins are no choice: they are on unless the organization opts
        out. *visible* reuses an already loaded ``list_visible`` result.
        """
        released = self.org_activations.enabled_plugin_ids(org_id)
        if visible is None:
            visible = list(self.plugins.list_visible(org_id, owner_id))
        return [
            plugin
            for plugin in visible
            if plugin.owner_id is not None
            or (plugin.id in released and plugin.enabled and plugin.published)
        ]

    def validate_workspace_plugin_selection(
        self,
        *,
        plugin_ids: list[uuid.UUID],
        credentials: list[Credential],
        owner: User | None,
        org_id: uuid.UUID,
        allow_unavailable: bool = False,
    ) -> list[PluginGap]:
        """Validate a complete plugin selection and return missing requirements."""
        desired = list(dict.fromkeys(plugin_ids))
        owner_id = None if owner is None else owner.id
        loaded = list(self.plugins.list_visible(org_id, owner_id))
        visible = {p.id: p for p in loaded}
        unknown = [pid for pid in desired if pid not in visible]
        if unknown:
            raise NotFoundError("Plugin", ", ".join(str(pid) for pid in unknown))
        available = {
            p.id
            for p in self._available_for_owner(
                org_id=org_id, owner_id=owner_id, visible=loaded
            )
        }
        unavailable = [pid for pid in desired if pid not in available]
        if unavailable and not allow_unavailable:
            raise ConflictError(
                "Plugins are not available for this organization: "
                + ", ".join(str(pid) for pid in unavailable),
                code="plugin_not_available",
            )
        plugins = [visible[pid] for pid in desired if pid not in unavailable]
        gaps = self._workspace_required_gaps(
            plugins=plugins,
            credentials=credentials,
            owner_id=owner_id,
            org_id=org_id,
        )
        return [gap for plugin in plugins for gap in gaps[plugin.id]]

    def list_workspace_plugins(
        self, *, workspace: object, org_id: uuid.UUID
    ) -> list[WorkspacePluginView]:
        """List the plugins a workspace may enable, with state + credential gaps.

        *workspace* is read as a :class:`WorkspaceScope`.
        """
        scope = WorkspaceScope.of(workspace)
        if scope is None:
            raise NotFoundError("Workspace")
        plugins = self._available_for_owner(org_id=org_id, owner_id=scope.owner_id)
        ws_enabled = self.workspace_activations.enabled_plugin_ids(scope.id)
        attached_credentials = CredentialSvc().list_workspace_credentials(scope.id)
        gaps = self._workspace_required_gaps(
            plugins=plugins,
            credentials=attached_credentials,
            owner_id=scope.owner_id,
            org_id=org_id,
        )
        return [
            WorkspacePluginView(
                id=plugin.id,
                name=plugin.name,
                slug=plugin.slug,
                description=plugin.description,
                organization_id=plugin.organization_id,
                is_global=plugin.scope == SCOPE_BUILTIN,
                origin=plugin.origin,
                scope=plugin.scope,
                icon_url=icon_url(plugin.icon.sha256) if plugin.icon else None,
                workspace_enabled=plugin.id in ws_enabled,
                missing_required_credentials=gaps[plugin.id],
                ready=not gaps[plugin.id],
            )
            for plugin in plugins
        ]

    def credential_removal_gaps(
        self,
        credential: Credential,
        *,
        workspace_id: uuid.UUID,
        org_id: uuid.UUID,
        owner_id: int | None = None,
    ) -> list[CredentialRemovalGap]:
        """Return a workspace's effective plugin requirements *credential* backs.

        ``org_id`` is the workspace's organization and ``owner_id`` its
        owner; the caller enumerates the workspaces that have *credential*
        attached.
        """
        selected = self.workspace_activations.enabled_plugin_ids(workspace_id)
        gaps: list[CredentialRemovalGap] = []
        for plugin in self._available_for_owner(org_id=org_id, owner_id=owner_id):
            if plugin.id not in selected:
                continue
            for requirement in self.requirements.list_for_plugin(plugin.id):
                if (
                    usable_credential(
                        requirement.credential,
                        service_id=requirement.credential_service_id,
                        owner_id=owner_id,
                        org_id=org_id,
                    )
                    and requirement.credential_id != credential.id
                ):
                    # The plugin brings its own credential; the attachment
                    # is not what it runs on.
                    continue
                if (
                    requirement.required
                    and requirement.credential_service_id == credential.service_id
                ):
                    gaps.append(
                        CredentialRemovalGap(
                            workspace_id=str(workspace_id),
                            plugin_id=str(plugin.id),
                            plugin_name=plugin.name,
                            key=requirement.key,
                            service_id=str(requirement.credential_service_id),
                            service_name=requirement.credential_service.name,
                        )
                    )
        return gaps
