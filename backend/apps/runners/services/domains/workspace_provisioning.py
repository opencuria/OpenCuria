"""Admit and dispatch the creation of workspaces from image versions."""

from __future__ import annotations

import logging
import re
import uuid
from typing import TYPE_CHECKING

from asgiref.sync import sync_to_async

from apps.licensing.services.admission import WindowsLicenseAdmission
from apps.runners.domain.desktop import (
    DEFAULT_DESKTOP_HEIGHT,
    DEFAULT_DESKTOP_WIDTH,
    validate_desktop_geometry,
)
from apps.runners.domain.provisioning import (
    clones_image_instance,
    disk_size_for,
    provisioning_command,
    validate_repository_urls,
)
from apps.runners.enums import TaskType
from apps.runners.exceptions import RunnerOfflineError
from apps.runners.services.qemu_resources import (
    resolve_qemu_resources,
    validate_runner_qemu_limits,
)
from apps.runners.services.windows_activation import windows_activation_payload
from apps.runners.services.workspace_capacity import WorkspaceCapacityService
from apps.runners.services.workspace_configuration import WorkspaceConfigurationService
from common.exceptions import ConflictError, NotFoundError
from common.generated import realtime_runner as runner_events
from common.utils import generate_uuid

from .workspace_lifecycle import task_workspace_operation

if TYPE_CHECKING:
    from apps.runners.models.images import ImageInstance
    from apps.runners.models.runners import Runner
    from apps.runners.models.workspaces import Task, Workspace
    from apps.runners.repositories.images import ImageInstanceRepository
    from apps.runners.services.infra.frontend_bus import FrontendBusService
    from apps.runners.services.infra.task_dispatch import TaskDispatchService

    from .credential_sync import CredentialSyncService

logger = logging.getLogger(__name__)


class WorkspaceProvisioningService:
    """Create workspaces from image versions and dispatch their provisioning."""

    def __init__(
        self,
        *,
        image_instances: type[ImageInstanceRepository],
        credential_sync: CredentialSyncService,
        frontend_bus: FrontendBusService,
        task_dispatch: TaskDispatchService,
    ) -> None:
        """Compose this service from explicit collaborators."""
        self.image_instances = image_instances
        self.credential_sync = credential_sync
        self.frontend_bus = frontend_bus
        self.task_dispatch = task_dispatch

    @staticmethod
    def _derive_workspace_name(
        name: str, repos: list[str], workspace_id: uuid.UUID
    ) -> str:
        """Return a non-empty workspace name from user input or sensible defaults."""
        trimmed = name.strip()
        if trimmed:
            return trimmed

        if repos:
            last_segment = repos[0].rstrip("/").split("/")[-1]
            cleaned = re.sub(r"\.git$", "", last_segment)
            if cleaned:
                return cleaned

        return f"workspace-{str(workspace_id)[:8]}"

    def _placement_for_image_instance(
        self,
        image: ImageInstance,
        *,
        user,
        organization_id: uuid.UUID | None = None,
        requested_runner_id: uuid.UUID | None = None,
    ) -> Runner:
        """Resolve the runner from the image, not origin_workspace.

        ``origin_workspace`` is provenance only. Captured images stay
        usable after the source workspace is deleted or pending deletion,
        but only for the user who captured them: a capture holds that
        user's workspace files.
        """
        if image.build_job_id is None and image.created_by_id != getattr(
            user, "id", None
        ):
            raise NotFoundError("Image version", str(image.id))
        selected_build_job = image.build_job
        if selected_build_job is not None:
            if (
                selected_build_job.status != "active"
                or selected_build_job.current_generation_id != image.id
            ):
                raise ConflictError("Selected image version is not active on runner")
            origin_definition = selected_build_job.image_definition
            if origin_definition is not None and not origin_definition.is_active:
                raise ConflictError(
                    "Selected image definition is not available for new workspaces"
                )
            runner = selected_build_job.runner
        else:
            runner = image.runner

        if runner is None:
            raise ConflictError(
                f"Image version '{image.id}' is missing runner placement"
            )
        if organization_id and runner.organization_id != organization_id:
            raise NotFoundError("Image version", str(image.id))
        if requested_runner_id is not None and requested_runner_id != runner.id:
            raise ConflictError(
                "Selected runner does not have the selected image version"
            )
        return runner

    async def create_workspace(
        self,
        *,
        name: str,
        repos: list[str],
        qemu_vcpus: int | None = None,
        qemu_memory_mb: int | None = None,
        qemu_disk_size_gb: int | None = None,
        desktop_width: int | None = None,
        desktop_height: int | None = None,
        credential_ids: list[uuid.UUID] | None = None,
        runner_id: uuid.UUID | None = None,
        image_instance_id: uuid.UUID | None = None,
        user=None,
        organization_id: uuid.UUID | None = None,
        plugin_ids: list[uuid.UUID] | None = None,
    ) -> tuple[Workspace, Task]:
        """
        Create a new workspace on a runner.

        If runner_id is not specified, any online runner in the
        organization is selected. ``credential_ids`` are resolved for
        ``user`` before anything is persisted or dispatched.

        Returns the created Workspace and Task records.
        """
        if image_instance_id is None:
            raise ConflictError("An image version is required")
        repos = validate_repository_urls(repos)

        resolved = (
            await self.credential_sync.resolve_credential_selection(
                credential_ids, user=user, organization_id=organization_id
            )
            if credential_ids is not None
            else None
        )

        selected_image = await sync_to_async(self.image_instances.get_by_id)(
            image_instance_id
        )
        if selected_image is None:
            raise NotFoundError("Image version", str(image_instance_id))

        if selected_image.status != "ready":
            raise ConflictError(f"Image version '{image_instance_id}' is not ready")

        runner = self._placement_for_image_instance(
            selected_image,
            user=user,
            organization_id=organization_id,
            requested_runner_id=runner_id,
        )
        if not runner.is_online:
            raise RunnerOfflineError(str(runner.id))

        validate_runner_qemu_limits(runner)
        (
            resolved_qemu_vcpus,
            resolved_qemu_memory_mb,
            resolved_qemu_disk_size_gb,
        ) = resolve_qemu_resources(
            runner=runner,
            qemu_vcpus=qemu_vcpus,
            qemu_memory_mb=qemu_memory_mb,
            qemu_disk_size_gb=qemu_disk_size_gb,
            guest_os=selected_image.guest_os,
        )
        await sync_to_async(WorkspaceCapacityService.ensure)(
            runner.id,
            vcpus=resolved_qemu_vcpus,
            memory_mb=resolved_qemu_memory_mb,
            disk_size_gb=resolved_qemu_disk_size_gb,
        )
        await sync_to_async(WindowsLicenseAdmission().preflight)(
            organization_id=runner.organization_id,
            guest_os=selected_image.guest_os,
            owner_id=getattr(user, "id", None),
        )

        resolved_desktop_width, resolved_desktop_height = validate_desktop_geometry(
            DEFAULT_DESKTOP_WIDTH if desktop_width is None else desktop_width,
            DEFAULT_DESKTOP_HEIGHT if desktop_height is None else desktop_height,
        )

        # Persist workspace, associations, plugin activations and task atomically.
        workspace_id = generate_uuid()
        workspace_name = self._derive_workspace_name(name, repos, workspace_id)
        task_id = generate_uuid()

        resolved_qemu_disk_size_gb = disk_size_for(
            resolved_qemu_disk_size_gb, selected_image
        )
        command = provisioning_command(
            workspace_id=workspace_id,
            workspace_name=workspace_name,
            image=selected_image,
            repos=[] if clones_image_instance(selected_image) else repos,
            qemu_vcpus=resolved_qemu_vcpus,
            qemu_memory_mb=resolved_qemu_memory_mb,
            qemu_disk_size_gb=resolved_qemu_disk_size_gb,
        )
        workspace_fields = {
            "workspace_id": workspace_id,
            "runner": runner,
            "name": workspace_name,
            "qemu_vcpus": resolved_qemu_vcpus,
            "qemu_memory_mb": resolved_qemu_memory_mb,
            "qemu_disk_size_gb": resolved_qemu_disk_size_gb,
            "desktop_width": resolved_desktop_width,
            "desktop_height": resolved_desktop_height,
            "base_image_instance": selected_image,
            "repos": command.payload.get("repos", []),
            "created_by": user,
        }
        workspace, task = await sync_to_async(
            WorkspaceConfigurationService().create, thread_sensitive=True
        )(
            workspace_fields=workspace_fields,
            runner=runner,
            user=user,
            organization_id=organization_id,
            credentials=list(resolved.credentials) if resolved is not None else [],
            plugin_ids=list(plugin_ids or []),
            task_id=task_id,
            operation_payload=command.payload,
            credentials_present=resolved is not None and resolved.has_material,
            task_type=command.task_type,
        )
        # The owner's other clients list the new workspace right away.
        self.frontend_bus.forward_workspace_status(workspace, task_id=str(task_id))
        # Dispatch to runner — include workspace_id so the runner
        # uses the same UUID the backend assigned.
        await self.task_dispatch.dispatch_workspace_task(
            runner=runner,
            event=command.event,
            task=task,
            workspace=workspace,
            operation=task_workspace_operation(command.task_type),
            payload={
                "task_id": str(task_id),
                **command.payload,
                **self.credential_sync.resolved_credentials_payload(resolved),
                **await sync_to_async(windows_activation_payload)(workspace),
            },
        )
        logger.info(
            "Dispatched create_workspace to runner %s (workspace=%s, task=%s)",
            runner.id,
            workspace_id,
            task_id,
        )
        return workspace, task

    async def create_workspace_from_image_instance(
        self,
        image_instance_id: uuid.UUID,
        name: str = "",
        credential_ids: list[uuid.UUID] | None = None,
        user=None,
        organization_id: uuid.UUID | None = None,
        plugin_ids: list[uuid.UUID] | None = None,
    ) -> tuple[Workspace, Task]:
        """Create a workspace from an image instance.

        Credentials are explicitly selected by the caller (``credential_ids``,
        resolved for ``user``) and persisted in the new workspace until a
        controlled stop. Captured images do not retain credential
        associations.
        """
        resolved = (
            await self.credential_sync.resolve_credential_selection(
                credential_ids, user=user, organization_id=organization_id
            )
            if credential_ids is not None
            else None
        )
        image = await sync_to_async(self.image_instances.get_by_id)(image_instance_id)
        if image is None:
            raise ValueError(f"Image version '{image_instance_id}' not found")

        if image.status != "ready":
            raise ConflictError(f"Image version '{image_instance_id}' is not ready")

        runner = self._placement_for_image_instance(
            image,
            user=user,
            organization_id=organization_id,
        )
        source_workspace = image.origin_workspace
        source_resources = (
            getattr(source_workspace, "qemu_vcpus", None),
            getattr(source_workspace, "qemu_memory_mb", None),
            disk_size_for(getattr(source_workspace, "qemu_disk_size_gb", None), image),
        )
        desktop_width = (
            source_workspace.desktop_width
            if source_workspace is not None
            else DEFAULT_DESKTOP_WIDTH
        )
        desktop_height = (
            source_workspace.desktop_height
            if source_workspace is not None
            else DEFAULT_DESKTOP_HEIGHT
        )

        if not runner.is_online:
            raise RunnerOfflineError(str(runner.id))

        validate_runner_qemu_limits(runner)
        (
            qemu_vcpus,
            qemu_memory_mb,
            qemu_disk_size_gb,
        ) = resolve_qemu_resources(
            runner=runner,
            qemu_vcpus=None,
            qemu_memory_mb=None,
            qemu_disk_size_gb=None,
            current=source_resources,
            guest_os=image.guest_os,
        )
        await sync_to_async(WorkspaceCapacityService.ensure)(
            runner.id,
            vcpus=qemu_vcpus,
            memory_mb=qemu_memory_mb,
            disk_size_gb=qemu_disk_size_gb,
        )
        await sync_to_async(WindowsLicenseAdmission().preflight)(
            organization_id=runner.organization_id,
            guest_os=image.guest_os,
            owner_id=getattr(user, "id", None),
        )

        workspace_id = generate_uuid()
        workspace_name = self._derive_workspace_name(name, [], workspace_id)
        if not name:
            workspace_name = f"{workspace_name} (clone)"

        task_id = generate_uuid()

        workspace, task = await sync_to_async(
            WorkspaceConfigurationService().create, thread_sensitive=True
        )(
            workspace_fields={
                "workspace_id": workspace_id,
                "runner": runner,
                "name": workspace_name,
                "qemu_vcpus": qemu_vcpus,
                "qemu_memory_mb": qemu_memory_mb,
                "qemu_disk_size_gb": qemu_disk_size_gb,
                "desktop_width": desktop_width,
                "desktop_height": desktop_height,
                "base_image_instance": image,
                "created_by": user,
            },
            runner=runner,
            user=user,
            organization_id=organization_id,
            credentials=list(resolved.credentials) if resolved is not None else [],
            plugin_ids=list(plugin_ids or []),
            task_id=task_id,
            credentials_present=resolved is not None and resolved.has_material,
            task_type=TaskType.CREATE_WORKSPACE_FROM_IMAGE_INSTANCE,
            operation_payload={
                "workspace_id": str(workspace_id),
                "workspace_name": workspace_name,
                "image_ref": image.runner_ref,
                "qemu_vcpus": qemu_vcpus,
                "qemu_memory_mb": qemu_memory_mb,
                "qemu_disk_size_gb": qemu_disk_size_gb,
                "guest_os": image.guest_os,
            },
        )
        # The owner's other clients list the new workspace right away.
        self.frontend_bus.forward_workspace_status(workspace, task_id=str(task_id))

        await self.task_dispatch.dispatch_workspace_task(
            runner=runner,
            event=runner_events.TASK_CREATE_WORKSPACE_FROM_IMAGE_INSTANCE,
            task=task,
            workspace=workspace,
            operation=task_workspace_operation(
                TaskType.CREATE_WORKSPACE_FROM_IMAGE_INSTANCE
            ),
            payload={
                "task_id": str(task_id),
                "workspace_id": str(workspace_id),
                "image_ref": image.runner_ref,
                "qemu_vcpus": qemu_vcpus,
                "qemu_memory_mb": qemu_memory_mb,
                "qemu_disk_size_gb": qemu_disk_size_gb,
                "guest_os": image.guest_os,
                **self.credential_sync.resolved_credentials_payload(resolved),
                **await sync_to_async(windows_activation_payload)(workspace),
            },
        )
        logger.info(
            "Dispatched create_workspace_from_image_instance "
            "(workspace=%s, image=%s, task=%s)",
            workspace_id,
            image_instance_id,
            task_id,
        )
        return workspace, task
