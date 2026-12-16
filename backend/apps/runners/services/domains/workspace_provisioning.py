"""Admit and dispatch the creation of workspaces from image versions."""

from __future__ import annotations

import re
import uuid
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

import structlog
from asgiref.sync import sync_to_async

from apps.licensing.services.admission import WindowsLicenseAdmission
from apps.runners.domain.desktop import (
    DEFAULT_DESKTOP_HEIGHT,
    DEFAULT_DESKTOP_WIDTH,
    validate_desktop_geometry,
)
from apps.runners.domain.provisioning import (
    ProvisioningRequest,
    clones_image_instance,
    disk_size_for,
    provisioning_command,
    validate_repository_urls,
)
from apps.runners.enums import TaskType
from apps.runners.exceptions import RunnerOfflineError
from apps.runners.models.workspaces import Workspace
from apps.runners.repositories.workspaces import NewWorkspace, QemuResources
from apps.runners.services.infra.task_dispatch import WorkspaceDispatch
from apps.runners.services.qemu_resources import (
    ResourceRequest,
    resolve_qemu_resources,
    validate_runner_qemu_limits,
)
from apps.runners.services.windows_activation import windows_activation_payload
from apps.runners.services.workspace_capacity import WorkspaceCapacityService
from apps.runners.services.workspace_configuration import (
    WorkspaceConfigurationService,
    WorkspaceSelection,
)
from common.exceptions import ConflictError, NotFoundError
from common.generated import realtime_runner as runner_events
from common.utils import generate_uuid

from .workspace_lifecycle import task_workspace_operation

if TYPE_CHECKING:
    from apps.accounts.models import User
    from apps.credentials.services.credentials import ResolvedCredentials
    from apps.runners.models.images import ImageInstance
    from apps.runners.models.runners import Runner
    from apps.runners.models.workspaces import Task
    from apps.runners.repositories.images import ImageInstanceRepository
    from apps.runners.services.infra.frontend_bus import FrontendBusService
    from apps.runners.services.infra.task_dispatch import TaskDispatchService

    from .credential_sync import CredentialSyncService

logger = structlog.get_logger(__name__)


@dataclass(frozen=True)
class Attachments:
    """Credentials and plugins a user attaches to a new workspace."""

    #: None attaches no credentials without resolving any.
    credential_ids: list[uuid.UUID] | None = None
    plugin_ids: list[uuid.UUID] | None = None


@dataclass(frozen=True)
class WorkspaceRequest:
    """A user's request for a new workspace from one image version."""

    image_instance_id: uuid.UUID | None
    name: str = ""
    repos: list[str] = field(default_factory=list[str])
    #: The runner the user expects to hold the image version.
    runner_id: uuid.UUID | None = None
    qemu_vcpus: int | None = None
    qemu_memory_mb: int | None = None
    qemu_disk_size_gb: int | None = None
    desktop_width: int | None = None
    desktop_height: int | None = None
    attachments: Attachments = field(default_factory=Attachments)


@dataclass(frozen=True)
class _Placement:
    """The runner a new workspace runs on and the organization it belongs to."""

    runner: Runner
    organization_id: uuid.UUID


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
        user: User | None,
        organization_id: uuid.UUID | None = None,
        requested_runner_id: uuid.UUID | None = None,
    ) -> _Placement:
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
            if not selected_build_job.image_definition.is_active:
                raise ConflictError(
                    "Selected image definition is not available for new workspaces"
                )
            runner = selected_build_job.runner
        else:
            runner = image.runner

        if organization_id is None:
            raise ConflictError("An organization is required to create a workspace")
        # Instance runners hold other organizations' images too.
        if not runner.serves(organization_id) or image.owner_organization_id not in {
            None,
            organization_id,
        }:
            raise NotFoundError("Image version", str(image.id))
        if requested_runner_id is not None and requested_runner_id != runner.id:
            raise ConflictError(
                "Selected runner does not have the selected image version"
            )
        return _Placement(runner, organization_id)

    async def _resolve(
        self,
        attachments: Attachments,
        user: User | None,
        organization_id: uuid.UUID | None,
    ) -> ResolvedCredentials | None:
        """Resolve the selected credentials for *user*; None when none are selected."""
        if attachments.credential_ids is None:
            return None
        return await self.credential_sync.resolve_credential_selection(
            attachments.credential_ids, user=user, organization_id=organization_id
        )

    async def _admit_guest(
        self,
        placement: _Placement,
        image: ImageInstance,
        requested: ResourceRequest,
        *,
        owner: User | None,
        current: ResourceRequest | None = None,
    ) -> QemuResources:
        """Check the runner can host the guest now; return its QEMU resources.

        *placement* is the runner and the organization the workspace belongs to.
        """
        runner = placement.runner
        if not runner.is_online:
            raise RunnerOfflineError(str(runner.id))
        validate_runner_qemu_limits(runner)
        resources = resolve_qemu_resources(
            runner=runner,
            requested=requested,
            current=current,
            guest_os=image.guest_os,
        )
        await sync_to_async(WorkspaceCapacityService.ensure)(
            runner.id,
            resources,
        )
        await sync_to_async(WindowsLicenseAdmission().preflight)(
            organization_id=placement.organization_id,
            guest_os=image.guest_os,
            owner_id=getattr(owner, "id", None),
        )
        return resources

    async def create_workspace(
        self,
        request: WorkspaceRequest,
        *,
        user: User | None = None,
        organization_id: uuid.UUID | None = None,
    ) -> tuple[Workspace, Task]:
        """Create a new workspace on the runner holding the requested image version.

        ``request.attachments.credential_ids`` are resolved for ``user`` before
        anything is persisted or dispatched.

        Returns the created Workspace and Task records.
        """
        image_instance_id = request.image_instance_id
        if image_instance_id is None:
            raise ConflictError("An image version is required")
        repos = validate_repository_urls(request.repos)
        resolved = await self._resolve(request.attachments, user, organization_id)
        selected_image = await sync_to_async(self.image_instances.get_by_id)(
            image_instance_id
        )
        if selected_image is None:
            raise NotFoundError("Image version", str(image_instance_id))

        if selected_image.status != "ready":
            raise ConflictError(f"Image version '{image_instance_id}' is not ready")

        placement = self._placement_for_image_instance(
            selected_image,
            user=user,
            organization_id=organization_id,
            requested_runner_id=request.runner_id,
        )
        vcpus, memory_mb, disk_size_gb = await self._admit_guest(
            placement,
            selected_image,
            (request.qemu_vcpus, request.qemu_memory_mb, request.qemu_disk_size_gb),
            owner=user,
        )
        geometry = validate_desktop_geometry(
            DEFAULT_DESKTOP_WIDTH
            if request.desktop_width is None
            else request.desktop_width,
            DEFAULT_DESKTOP_HEIGHT
            if request.desktop_height is None
            else request.desktop_height,
        )

        # Persist workspace, associations, plugin activations and task atomically.
        workspace_id = generate_uuid()
        workspace_name = self._derive_workspace_name(request.name, repos, workspace_id)
        task_id = generate_uuid()

        disk_size_gb = disk_size_for(disk_size_gb, selected_image)
        # A clone carries its source's files; repos are cloned only on fresh images.
        repos = [] if clones_image_instance(selected_image) else repos
        command = provisioning_command(
            ProvisioningRequest(
                workspace_id=workspace_id,
                workspace_name=workspace_name,
                image=selected_image,
                repos=repos,
                qemu_vcpus=vcpus,
                qemu_memory_mb=memory_mb,
                qemu_disk_size_gb=disk_size_gb,
            )
        )
        workspace, task = await sync_to_async(
            WorkspaceConfigurationService().create, thread_sensitive=True
        )(
            NewWorkspace(
                workspace_id=workspace_id,
                runner=placement.runner,
                organization_id=placement.organization_id,
                name=workspace_name,
                base_image_instance=selected_image,
                qemu_vcpus=vcpus,
                qemu_memory_mb=memory_mb,
                qemu_disk_size_gb=disk_size_gb,
                desktop_width=geometry[0],
                desktop_height=geometry[1],
                repos=list(repos),
                created_by=user,
            ),
            _selection(resolved, organization_id, request.attachments),
            task_id=task_id,
            task_type=command.task_type,
            operation_payload=command.payload,
        )
        # The owner's other clients list the new workspace right away.
        self.frontend_bus.forward_workspace_status(workspace, task_id=str(task_id))
        # Dispatch to runner — include workspace_id so the runner
        # uses the same UUID the backend assigned.
        await self.task_dispatch.dispatch_workspace_task(
            WorkspaceDispatch(
                runner=placement.runner,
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
        )
        logger.info(
            "create_workspace_dispatched",
            runner_id=str(placement.runner.id),
            workspace_id=workspace_id,
            task_id=task_id,
        )
        return workspace, task

    async def create_workspace_from_image_instance(
        self,
        image_instance_id: uuid.UUID,
        *,
        name: str = "",
        attachments: Attachments | None = None,
        user: User | None = None,
        organization_id: uuid.UUID | None = None,
    ) -> tuple[Workspace, Task]:
        """Create a workspace from an image instance.

        Credentials are explicitly selected by the caller (``attachments``,
        resolved for ``user``) and persisted in the new workspace until a
        controlled stop. Captured images do not retain credential
        associations.
        """
        attachments = attachments or Attachments()
        resolved = await self._resolve(attachments, user, organization_id)
        image = await sync_to_async(self.image_instances.get_by_id)(image_instance_id)
        if image is None:
            raise ValueError(f"Image version '{image_instance_id}' not found")

        if image.status != "ready":
            raise ConflictError(f"Image version '{image_instance_id}' is not ready")

        placement = self._placement_for_image_instance(
            image,
            user=user,
            organization_id=organization_id,
        )
        runner = placement.runner
        source = image.origin_workspace
        source = source if isinstance(source, Workspace) else None
        resources = await self._admit_guest(
            placement,
            image,
            (None, None, None),
            owner=user,
            current=(
                None if source is None else source.qemu_vcpus,
                None if source is None else source.qemu_memory_mb,
                disk_size_for(
                    None if source is None else source.qemu_disk_size_gb, image
                ),
            ),
        )

        workspace_id = generate_uuid()
        workspace_name = self._derive_workspace_name(name, [], workspace_id)
        if not name:
            workspace_name = f"{workspace_name} (clone)"

        task_id = generate_uuid()

        workspace, task = await sync_to_async(
            WorkspaceConfigurationService().create, thread_sensitive=True
        )(
            NewWorkspace(
                workspace_id=workspace_id,
                runner=placement.runner,
                organization_id=placement.organization_id,
                name=workspace_name,
                base_image_instance=image,
                qemu_vcpus=resources[0],
                qemu_memory_mb=resources[1],
                qemu_disk_size_gb=resources[2],
                desktop_width=(
                    DEFAULT_DESKTOP_WIDTH if source is None else source.desktop_width
                ),
                desktop_height=(
                    DEFAULT_DESKTOP_HEIGHT if source is None else source.desktop_height
                ),
                created_by=user,
            ),
            _selection(resolved, organization_id, attachments),
            task_id=task_id,
            task_type=TaskType.CREATE_WORKSPACE_FROM_IMAGE_INSTANCE,
            operation_payload=_clone_payload(
                workspace_id, workspace_name, image, resources
            ),
        )
        # The owner's other clients list the new workspace right away.
        self.frontend_bus.forward_workspace_status(workspace, task_id=str(task_id))

        await self.task_dispatch.dispatch_workspace_task(
            WorkspaceDispatch(
                runner=runner,
                event=runner_events.TASK_CREATE_WORKSPACE_FROM_IMAGE_INSTANCE,
                task=task,
                workspace=workspace,
                operation=task_workspace_operation(
                    TaskType.CREATE_WORKSPACE_FROM_IMAGE_INSTANCE
                ),
                payload={
                    "task_id": str(task_id),
                    **_clone_payload(workspace_id, None, image, resources),
                    **self.credential_sync.resolved_credentials_payload(resolved),
                    **await sync_to_async(windows_activation_payload)(workspace),
                },
            )
        )
        logger.info(
            "create_workspace_from_image_instance_dispatched",
            workspace_id=workspace_id,
            image_instance_id=image_instance_id,
            task_id=task_id,
        )
        return workspace, task


def _selection(
    resolved: ResolvedCredentials | None,
    organization_id: uuid.UUID | None,
    attachments: Attachments,
) -> WorkspaceSelection:
    """Return the selections a new workspace is created with."""
    if organization_id is None:
        raise ConflictError("An organization is required to create a workspace")
    return WorkspaceSelection(
        organization_id=organization_id,
        credentials=list(resolved.credentials) if resolved is not None else [],
        plugin_ids=list(attachments.plugin_ids or []),
        credentials_present=resolved is not None and resolved.has_material,
    )


def _clone_payload(
    workspace_id: uuid.UUID,
    workspace_name: str | None,
    image: ImageInstance,
    resources: QemuResources,
) -> dict[str, object]:
    """Return the clone command inputs; the persisted copy also names the workspace."""
    payload: dict[str, object] = {"workspace_id": str(workspace_id)}
    if workspace_name is not None:
        payload["workspace_name"] = workspace_name
    payload.update(
        image_ref=image.runner_ref,
        qemu_vcpus=resources[0],
        qemu_memory_mb=resources[1],
        qemu_disk_size_gb=resources[2],
        guest_os=image.guest_os,
    )
    return payload
