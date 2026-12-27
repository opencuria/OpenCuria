"""Atomic workspace credential/plugin configuration operations."""

from __future__ import annotations

import uuid
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING

from apps.credentials.services.credentials import CredentialSvc
from apps.licensing.services.admission import WindowsLicenseAdmission
from apps.plugins.schemas import CredentialRemovalGap
from apps.plugins.services.workspace_selection import (
    PluginSelectionError,
    WorkspacePluginService,
)
from apps.runners.domain.provisioning import disk_size_for
from apps.runners.enums import TaskType
from apps.runners.exceptions import WorkspaceOwnerRequiredError
from apps.runners.repositories.lifecycle import (
    UNREPRODUCIBLE_CREDENTIALS,
    NewTask,
    TaskRepository,
)
from apps.runners.repositories.workspace_configuration import (
    WorkspaceConfigurationRepository,
)
from apps.runners.repositories.workspaces import (
    DesktopGeometry,
    NewWorkspace,
    QemuResources,
    WorkspaceRepository,
)
from apps.runners.services.windows_activation import LicensedWorkspaceView
from common.exceptions import ConflictError, NotFoundError
from common.utils import generate_uuid
from common.workspace_sharing import WorkspaceAccess, WorkspaceSharing, access_level

from .workspace_capacity import WorkspaceCapacityService

if TYPE_CHECKING:
    from apps.accounts.models import User
    from apps.credentials.models import Credential
    from apps.runners.models.workspaces import Task, Workspace


@dataclass(frozen=True)
class WorkspaceSelection:
    """What the owner attached to a new workspace, checked again under lock."""

    organization_id: uuid.UUID
    credentials: list[Credential] = field(default_factory=list["Credential"])
    plugin_ids: list[uuid.UUID] = field(default_factory=list[uuid.UUID])
    #: Whether the selected credentials carry material to install.
    credentials_present: bool = False


@dataclass(frozen=True)
class WorkspaceChanges:
    """Configuration changes of an existing workspace; None keeps a value."""

    name: str | None = None
    credentials: list[Credential] | None = None
    plugin_ids: list[uuid.UUID] | None = None
    qemu_values: QemuResources | None = None
    desktop_values: DesktopGeometry | None = None
    sharing: WorkspaceSharing | None = None

    @property
    def owner_only(self) -> bool:
        """Whether the changes touch what only the owner may change."""
        return (
            self.credentials is not None
            or self.plugin_ids is not None
            or self.sharing is not None
        )


class WorkspaceConfigurationService:
    """Validate final selections and persist workspace configuration atomically."""

    def __init__(self) -> None:
        self.workspaces = WorkspaceRepository
        self.tasks = TaskRepository
        self.repository = WorkspaceConfigurationRepository
        self.plugins = WorkspacePluginService()
        self.licenses = WindowsLicenseAdmission()

    def create(
        self,
        new: NewWorkspace,
        selection: WorkspaceSelection,
        *,
        task_id: uuid.UUID,
        task_type: TaskType = TaskType.CREATE_WORKSPACE,
        operation_payload: Mapping[str, object] | None = None,
    ) -> tuple[Workspace, Task]:
        """Create workspace, selections, task, and initial state atomically."""
        user = new.created_by
        with self.repository.creating(
            new.runner.id, new.base_image_instance.id
        ) as selected:
            if selected.captured_image_id and (
                user is None or selected.created_by_id != user.id
            ):
                raise NotFoundError("Image version", str(selected.id))
            new = replace(
                new,
                base_image_instance=selected,
                qemu_disk_size_gb=disk_size_for(new.qemu_disk_size_gb, selected),
            )
            if operation_payload is not None:
                operation_payload = {
                    **operation_payload,
                    "qemu_disk_size_gb": new.qemu_disk_size_gb,
                }
            WorkspaceCapacityService.ensure(
                new.runner.id,
                (new.qemu_vcpus, new.qemu_memory_mb, new.qemu_disk_size_gb),
            )
            credentials = self._resolve_final_credentials(
                selection.credentials, owner=user, org_id=selection.organization_id
            )
            self._require_plugin_credentials(
                selection.plugin_ids,
                credentials,
                owner=user,
                org_id=selection.organization_id,
            )
            if (
                selection.credentials_present
                and not credentials
                and operation_payload is not None
            ):
                operation_payload = {
                    **operation_payload,
                    UNREPRODUCIBLE_CREDENTIALS: True,
                }
            workspace = self.repository.initialize(
                new,
                credentials=credentials,
                credentials_present=selection.credentials_present,
            )
            # Windows guests reserve their license with the workspace.
            self.licenses.admit(LicensedWorkspaceView(workspace))
            self.plugins.replace_workspace_selection(
                workspace.id, selection.plugin_ids, enabled_by=user
            )
            task = self.tasks.create(
                NewTask(
                    task_id=task_id,
                    runner=new.runner,
                    task_type=task_type,
                    workspace=workspace,
                    operation_payload=operation_payload,
                )
            )
            return self.workspaces.get_by_id(workspace.id) or workspace, task

    def update(
        self,
        workspace_id: uuid.UUID,
        changes: WorkspaceChanges,
        *,
        user: User,
        organization_id: uuid.UUID,
    ) -> tuple[Workspace, Task | None]:
        """Validate and replace final associations/name under a workspace lock.

        Members who manage a shared workspace change its name, resources and
        desktop; sharing, credentials and plugins stay with the owner.
        Return the workspace and, for a running guest with new resources, the
        update task to dispatch once the transaction commits.

        Raises:
            NotFoundError: When the user may not manage the workspace.
            WorkspaceOwnerRequiredError: When a member changes what only the
                owner may change.
        """
        with self.repository.updating(workspace_id) as locked:
            workspace = locked
            access = access_level(
                sharing=workspace.sharing,
                owner_id=workspace.created_by_id,
                user_id=user.id,
            )
            if (
                access is None
                or not access.allows(WorkspaceAccess.MANAGE)
                or workspace.organization_id != organization_id
            ):
                raise NotFoundError("Workspace", str(workspace_id))
            if changes.owner_only and access != WorkspaceAccess.OWNER:
                raise WorkspaceOwnerRequiredError()
            # The capture parent keeps its hold between child tasks, when
            # current_task_id has already been cleared. Recheck both under lock.
            if workspace.active_operation or workspace.current_task_id:
                raise ConflictError("Workspace lifecycle outcome unresolved")
            if changes.qemu_values is not None:
                self._admit_resources(workspace, changes.qemu_values)
            current_credentials = self.workspaces.list_attached_credentials(
                workspace.id
            )
            final_credentials = self._resolve_final_credentials(
                current_credentials
                if changes.credentials is None
                else changes.credentials,
                owner=workspace.created_by,
                org_id=organization_id,
            )
            current_plugins = list(self.plugins.workspace_plugin_ids(workspace.id))
            self._require_plugin_credentials(
                current_plugins if changes.plugin_ids is None else changes.plugin_ids,
                final_credentials,
                owner=workspace.created_by,
                org_id=organization_id,
                allow_unavailable=changes.plugin_ids is None,
            )
            previous_resources = (
                WorkspaceCapacityService.previous_resources(workspace)
                if changes.qemu_values is not None and workspace.status == "running"
                else None
            )
            self.workspaces.replace_configuration(
                workspace,
                name=changes.name,
                credentials=(
                    final_credentials if changes.credentials is not None else None
                ),
                qemu_values=changes.qemu_values,
                desktop_values=changes.desktop_values,
            )
            if changes.sharing is not None:
                self.workspaces.set_sharing(workspace, changes.sharing)
            if changes.plugin_ids is not None:
                self.plugins.replace_workspace_selection(
                    workspace.id, changes.plugin_ids, enabled_by=user
                )
            if changes.credentials is not None or changes.plugin_ids is not None:
                self.workspaces.mark_configuration_updated(workspace)
            workspace = self.workspaces.get_by_id(workspace.id) or workspace
            if changes.qemu_values is None or workspace.status != "running":
                return workspace, None
            task = self.tasks.create(
                NewTask(
                    task_id=generate_uuid(),
                    runner=workspace.runner,
                    task_type=TaskType.UPDATE_WORKSPACE,
                    workspace=workspace,
                    operation_payload={"_previous_qemu_resources": previous_resources},
                )
            )
            return workspace, task

    @staticmethod
    def _admit_resources(workspace: Workspace, qemu_values: QemuResources) -> None:
        """Refuse a smaller disk and resources the runner cannot host."""
        disk_floor = WorkspaceCapacityService.previous_resources(workspace)[
            "disk_size_gb"
        ]
        if qemu_values[2] < disk_floor:
            raise ConflictError(
                "Workspace disk size cannot be reduced; "
                f"the retained volume requires at least {disk_floor} GiB"
            )
        if workspace.status in {"running", "stopped"}:
            WorkspaceCapacityService.ensure(
                workspace.runner_id,
                qemu_values,
                exclude_workspace_id=workspace.id,
                reserve_compute=workspace.status == "running",
            )

    def _require_plugin_credentials(
        self,
        plugin_ids: list[uuid.UUID],
        credentials: list[Credential],
        *,
        owner: User | None,
        org_id: uuid.UUID,
        allow_unavailable: bool = False,
    ) -> None:
        """Raise when a selected plugin misses a credential it requires."""
        gaps = self.plugins.validate_workspace_plugin_selection(
            plugin_ids=plugin_ids,
            credentials=credentials,
            owner=owner,
            org_id=org_id,
            allow_unavailable=allow_unavailable,
        )
        if gaps:
            raise PluginSelectionError(
                "Missing required credentials for selected plugins", gaps
            )

    def credential_deletion_blockers(
        self, credential: Credential
    ) -> list[CredentialRemovalGap]:
        """Return effective plugin requirements that still need *credential*.

        Covers every workspace with the credential attached, each evaluated
        against its own organization's plugin activations.
        """
        gaps: list[CredentialRemovalGap] = []
        for workspace_id in self.workspaces.list_ids_for_credential(credential.id):
            workspace = self.workspaces.get_by_id(workspace_id)
            if workspace is None:
                continue
            gaps.extend(
                self.plugins.credential_removal_gaps(
                    credential,
                    workspace_id=workspace.id,
                    org_id=workspace.organization_id,
                    owner_id=workspace.created_by_id,
                )
            )
        return gaps

    @staticmethod
    def _resolve_final_credentials(
        credentials: list[Credential], *, owner: User | None, org_id: uuid.UUID
    ) -> list[Credential]:
        """Revalidate owner, service boundaries, OAuth bindings and uniqueness."""
        if not credentials:
            return []
        if owner is None:
            raise ConflictError("Only a workspace owner can attach credentials")
        return (
            CredentialSvc()
            .resolve_credentials(
                [credential.id for credential in credentials],
                user=owner,
                org_id=org_id,
            )
            .credentials
        )
