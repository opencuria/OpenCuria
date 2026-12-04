"""Atomic workspace credential/plugin configuration operations."""

from __future__ import annotations

import uuid
from typing import TYPE_CHECKING, Any

from apps.credentials.services.credentials import CredentialSvc
from apps.licensing.services.admission import WindowsLicenseAdmission
from apps.plugins.services.workspace_selection import (
    PluginSelectionError,
    WorkspacePluginService,
)
from apps.runners.domain.provisioning import disk_size_for
from apps.runners.enums import TaskType
from apps.runners.repositories.lifecycle import NewTask, TaskRepository
from apps.runners.repositories.workspace_configuration import (
    WorkspaceConfigurationRepository,
)
from apps.runners.repositories.workspaces import WorkspaceRepository
from common.exceptions import ConflictError, NotFoundError
from common.utils import generate_uuid

from .workspace_capacity import WorkspaceCapacityService

if TYPE_CHECKING:
    from apps.runners.models.workspaces import Task, Workspace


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
        *,
        workspace_fields: dict,
        runner: Any,
        user: Any,
        organization_id: uuid.UUID,
        credentials: list,
        plugin_ids: list[uuid.UUID],
        task_id: uuid.UUID,
        operation_payload: dict | None = None,
        credentials_present: bool = False,
        task_type: TaskType = TaskType.CREATE_WORKSPACE,
    ) -> tuple[Workspace, Task]:
        """Create workspace, selections, task, and initial state atomically."""
        with self.repository.creating(
            runner.id, workspace_fields["base_image_instance"].id
        ) as selected:
            if selected.captured_image_id and (
                user is None or selected.created_by_id != user.id
            ):
                raise NotFoundError("Image version", str(selected.id))
            workspace_fields["base_image_instance"] = selected
            workspace_fields["qemu_disk_size_gb"] = disk_size_for(
                workspace_fields.get("qemu_disk_size_gb"), selected
            )
            if operation_payload is not None:
                operation_payload = {
                    **operation_payload,
                    "qemu_disk_size_gb": workspace_fields["qemu_disk_size_gb"],
                }
            WorkspaceCapacityService.ensure(
                runner.id,
                vcpus=workspace_fields.get("qemu_vcpus"),
                memory_mb=workspace_fields.get("qemu_memory_mb"),
                disk_size_gb=workspace_fields.get("qemu_disk_size_gb"),
            )
            credentials = self._resolve_final_credentials(
                credentials, owner=user, org_id=organization_id
            )
            gaps = self.plugins.validate_workspace_plugin_selection(
                plugin_ids=plugin_ids,
                credentials=credentials,
                owner=user,
                org_id=organization_id,
            )
            if gaps:
                raise PluginSelectionError(
                    "Missing required credentials for selected plugins", gaps
                )
            if (
                credentials_present
                and not credentials
                and operation_payload is not None
            ):
                operation_payload = {
                    **operation_payload,
                    "_unreproducible_credentials": True,
                }
            workspace = self.repository.initialize(
                workspace_fields=workspace_fields,
                user=user,
                credentials=credentials,
                credentials_present=credentials_present,
            )
            # Windows guests reserve their license with the workspace.
            self.licenses.admit(workspace)
            self.plugins.replace_workspace_selection(
                workspace.id, plugin_ids, enabled_by=user
            )
            task = self.tasks.create(
                NewTask(
                    task_id=task_id,
                    runner=runner,
                    task_type=task_type,
                    workspace=workspace,
                    operation_payload=operation_payload,
                )
            )
            return self.workspaces.get_by_id(workspace.id), task

    def update(
        self,
        *,
        workspace_id: uuid.UUID,
        user: Any,
        organization_id: uuid.UUID,
        credentials: list | None,
        plugin_ids: list[uuid.UUID] | None,
        name: str | None = None,
        qemu_values: tuple | None = None,
        desktop_values: tuple | None = None,
    ) -> Workspace:
        """Validate and replace final associations/name under a workspace lock."""
        with self.repository.updating(workspace_id) as workspace:
            if (
                workspace.created_by_id != user.id
                or workspace.runner.organization_id != organization_id
            ):
                raise NotFoundError("Workspace", str(workspace_id))
            # The capture parent keeps its hold between child tasks, when
            # current_task_id has already been cleared. Recheck both under lock.
            if workspace.active_operation or workspace.current_task_id:
                raise ConflictError("Workspace lifecycle outcome unresolved")
            if qemu_values is not None:
                requested_disk = (
                    qemu_values[2]
                    if qemu_values[2] is not None
                    else workspace.runner.qemu_default_disk_size_gb
                )
                disk_floor = WorkspaceCapacityService.previous_resources(workspace)[
                    "disk_size_gb"
                ]
                if requested_disk < disk_floor:
                    raise ConflictError(
                        "Workspace disk size cannot be reduced; "
                        f"the retained volume requires at least {disk_floor} GiB"
                    )
            if qemu_values is not None and workspace.status in {"running", "stopped"}:
                WorkspaceCapacityService.ensure(
                    workspace.runner_id,
                    vcpus=qemu_values[0],
                    memory_mb=qemu_values[1],
                    disk_size_gb=qemu_values[2],
                    exclude_workspace_id=workspace.id,
                    reserve_compute=workspace.status == "running",
                )
            current_credentials = self.workspaces.list_attached_credentials(
                workspace.id
            )
            final_credentials = self._resolve_final_credentials(
                current_credentials if credentials is None else credentials,
                owner=workspace.created_by,
                org_id=organization_id,
            )
            current_plugins = list(self.plugins.workspace_plugin_ids(workspace.id))
            final_plugins = current_plugins if plugin_ids is None else plugin_ids
            gaps = self.plugins.validate_workspace_plugin_selection(
                plugin_ids=final_plugins,
                credentials=final_credentials,
                owner=workspace.created_by,
                org_id=organization_id,
                allow_unavailable=(plugin_ids is None),
            )
            if gaps:
                raise PluginSelectionError(
                    "Missing required credentials for selected plugins", gaps
                )
            previous_resources = (
                WorkspaceCapacityService.previous_resources(workspace)
                if qemu_values is not None and workspace.status == "running"
                else None
            )
            self.workspaces.replace_configuration(
                workspace,
                name=name,
                credentials=(final_credentials if credentials is not None else None),
                qemu_values=qemu_values,
                desktop_values=desktop_values,
            )
            if plugin_ids is not None:
                self.plugins.replace_workspace_selection(
                    workspace.id, plugin_ids, enabled_by=user
                )
            if credentials is not None or plugin_ids is not None:
                self.workspaces.mark_configuration_updated(workspace)
            workspace = self.workspaces.get_by_id(workspace.id)
            if qemu_values is not None and workspace.status == "running":
                workspace._lifecycle_task = self.tasks.create(
                    NewTask(
                        task_id=generate_uuid(),
                        runner=workspace.runner,
                        task_type=TaskType.UPDATE_WORKSPACE,
                        workspace=workspace,
                        operation_payload={
                            "_previous_qemu_resources": previous_resources,
                        },
                    )
                )
            return workspace

    def credential_deletion_blockers(self, credential: Any) -> list[dict]:
        """Return effective plugin requirements that still need *credential*.

        Covers every workspace with the credential attached, each evaluated
        against its own organization's plugin activations.
        """
        gaps = []
        for workspace_id in self.workspaces.list_ids_for_credential(credential.id):
            workspace = self.workspaces.get_by_id(workspace_id)
            if workspace is None or workspace.runner.organization_id is None:
                continue
            gaps.extend(
                self.plugins.credential_removal_gaps(
                    credential,
                    workspace_id=workspace.id,
                    org_id=workspace.runner.organization_id,
                    owner_id=workspace.created_by_id,
                )
            )
        return gaps

    @staticmethod
    def _resolve_final_credentials(
        credentials: list, *, owner: Any, org_id: uuid.UUID
    ) -> list:
        """Revalidate owner, service boundaries, OAuth bindings and uniqueness."""
        return (
            CredentialSvc()
            .resolve_credentials(
                [credential.id for credential in credentials],
                user=owner,
                org_id=org_id,
            )
            .credentials
        )
