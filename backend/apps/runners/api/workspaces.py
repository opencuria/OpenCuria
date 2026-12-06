"""Workspace listing, creation, settings and lifecycle actions."""

from __future__ import annotations

import uuid

from asgiref.sync import sync_to_async
from django.http import HttpRequest
from ninja import Router, Status

from apps.accounts.api_auth import authenticated_user, check_api_key_permission
from apps.accounts.models import APIKeyPermission
from apps.credentials.services.credentials import CredentialSvc
from apps.organizations.services import OrganizationService
from apps.plugins.services.workspace_selection import WorkspacePluginService
from apps.runners.exceptions import RunnerOfflineError
from apps.runners.schemas.workspaces import (
    TaskOut,
    WorkspaceCreateIn,
    WorkspaceCreateOut,
    WorkspaceOut,
    WorkspaceRecreateIn,
    WorkspaceRecreateOut,
    WorkspaceUpdateIn,
    WorkspaceUpdateOut,
)
from apps.runners.services.composition import get_runner_service
from apps.runners.services.domains.workspace_lifecycle import WorkspaceEdit
from apps.runners.services.domains.workspace_provisioning import (
    Attachments,
    WorkspaceRequest,
)
from apps.runners.services.workspace_reads import WorkspaceReadService
from common.api_errors import api_key_permission_denied, error_status
from common.exceptions import ConflictError, NotFoundError
from common.request_context import get_organization_id
from common.schemas import ErrorOut
from common.workspace_lifecycle import WorkspaceOperation

from .common import (
    get_owned_workspace,
    get_owned_workspace_async,
    require_org_membership_async,
)

workspace_router = Router(tags=["workspaces"])


def _operation(value: str | None) -> WorkspaceOperation | None:
    """Return a stored blocking operation as its contract value."""
    return WorkspaceOperation(value) if value else None


@workspace_router.get(
    "/", response={200: list[WorkspaceOut], 403: ErrorOut}, summary="List workspaces"
)
def list_workspaces(request: HttpRequest, runner_id: uuid.UUID | None = None):
    """
    Return workspaces for the user in the active organization.
    """
    if not check_api_key_permission(request, APIKeyPermission.WORKSPACES_READ):
        return api_key_permission_denied(APIKeyPermission.WORKSPACES_READ.value)
    org_id = get_organization_id(request)
    org_service = OrganizationService()
    org_service.require_membership(request.user, org_id)

    service = get_runner_service()
    workspaces = service.runner_lifecycle.list_workspaces(
        runner_id=runner_id,
        organization_id=org_id,
        user=request.user,
    )
    reads = WorkspaceReadService()
    return Status(
        200, [WorkspaceOut(**data) for data in reads.describe_many(workspaces)]
    )


@workspace_router.post(
    "/",
    response={202: WorkspaceCreateOut, 403: ErrorOut, 404: ErrorOut, 409: ErrorOut},
    summary="Create a workspace",
)
async def create_workspace(request: HttpRequest, payload: WorkspaceCreateIn):
    """Create a workspace — dispatches async task to a runner."""
    if not check_api_key_permission(request, APIKeyPermission.WORKSPACES_CREATE):
        return api_key_permission_denied(APIKeyPermission.WORKSPACES_CREATE.value)
    if payload.plugin_ids and not check_api_key_permission(
        request, APIKeyPermission.PLUGINS_WRITE
    ):
        return api_key_permission_denied(APIKeyPermission.PLUGINS_WRITE.value)
    if "credential_ids" in payload.model_fields_set and not check_api_key_permission(
        request, APIKeyPermission.CREDENTIALS_READ
    ):
        return api_key_permission_denied(APIKeyPermission.CREDENTIALS_READ.value)
    org_id = get_organization_id(request)
    await require_org_membership_async(request, org_id)

    service = get_runner_service()
    try:
        if not payload.image_instance_id:
            return Status(
                409,
                ErrorOut(
                    detail="An image version must be selected to create a workspace",
                    code="image_instance_required",
                ),
            )
        workspace, task = await service.workspace_provisioning.create_workspace(
            WorkspaceRequest(
                image_instance_id=payload.image_instance_id,
                name=payload.name,
                repos=payload.repos,
                runner_id=payload.runner_id,
                qemu_vcpus=payload.qemu_vcpus,
                qemu_memory_mb=payload.qemu_memory_mb,
                qemu_disk_size_gb=payload.qemu_disk_size_gb,
                desktop_width=payload.desktop_width,
                desktop_height=payload.desktop_height,
                attachments=Attachments(payload.credential_ids, payload.plugin_ids),
            ),
            user=authenticated_user(request),
            organization_id=org_id,
        )
        plugin_ids = await sync_to_async(
            WorkspacePluginService().list_workspace_plugin_ids_many
        )([workspace.id])
        return Status(
            202,
            WorkspaceCreateOut(
                workspace_id=workspace.id,
                task_id=task.id,
                status=workspace.status,
                plugin_ids=plugin_ids[workspace.id],
            ),
        )
    except NotFoundError as e:
        return error_status(404, e)
    except ConflictError as e:
        return error_status(409, e)
    except ValueError as e:
        return Status(400, ErrorOut(detail=str(e), code="invalid_credentials"))
    except RuntimeError as e:
        return Status(409, ErrorOut(detail=str(e), code="runner_call_failed"))


@workspace_router.get(
    "/{workspace_id}/",
    response={200: WorkspaceOut, 403: ErrorOut, 404: ErrorOut},
)
def get_workspace(request: HttpRequest, workspace_id: uuid.UUID):
    """Return workspace details."""
    if not check_api_key_permission(request, APIKeyPermission.WORKSPACES_READ):
        return api_key_permission_denied(APIKeyPermission.WORKSPACES_READ.value)
    org_id = get_organization_id(request)
    try:
        workspace = get_owned_workspace(request, org_id, workspace_id)
        return Status(200, WorkspaceOut(**WorkspaceReadService().describe(workspace)))
    except NotFoundError as e:
        return error_status(404, e)


@workspace_router.patch(
    "/{workspace_id}/",
    response={
        200: WorkspaceUpdateOut,
        400: ErrorOut,
        403: ErrorOut,
        404: ErrorOut,
        409: ErrorOut,
    },
    summary="Update a workspace",
)
async def update_workspace(
    request: HttpRequest, workspace_id: uuid.UUID, payload: WorkspaceUpdateIn
):
    """Update mutable workspace metadata."""
    if not check_api_key_permission(request, APIKeyPermission.WORKSPACES_UPDATE):
        return api_key_permission_denied(APIKeyPermission.WORKSPACES_UPDATE.value)
    if payload.plugin_ids is not None and not check_api_key_permission(
        request, APIKeyPermission.PLUGINS_WRITE
    ):
        return api_key_permission_denied(APIKeyPermission.PLUGINS_WRITE.value)
    if payload.credential_ids is not None and not check_api_key_permission(
        request, APIKeyPermission.CREDENTIALS_READ
    ):
        return api_key_permission_denied(APIKeyPermission.CREDENTIALS_READ.value)
    org_id = get_organization_id(request)
    service = get_runner_service()
    try:
        await get_owned_workspace_async(request, org_id, workspace_id)

        update = await service.workspace_lifecycle.update_workspace(
            workspace_id,
            WorkspaceEdit(
                name=payload.name,
                credential_ids=payload.credential_ids,
                plugin_ids=payload.plugin_ids,
                resources=(
                    payload.qemu_vcpus,
                    payload.qemu_memory_mb,
                    payload.qemu_disk_size_gb,
                ),
                desktop=(payload.desktop_width, payload.desktop_height),
            ),
            user=authenticated_user(request),
            organization_id=org_id,
        )
        workspace = update.workspace
        persisted_plugin_ids = await sync_to_async(
            WorkspacePluginService().list_workspace_plugin_ids_many
        )([workspace.id])
        credential_ids = await sync_to_async(
            CredentialSvc().workspace_credential_ids_many
        )([workspace.id])
        return Status(
            200,
            WorkspaceUpdateOut(
                id=workspace.id,
                name=workspace.name,
                updated_at=workspace.updated_at,
                active_operation=_operation(workspace.active_operation),
                intervention_required=workspace.intervention_required,
                lifecycle_diagnostic=workspace.lifecycle_diagnostic,
                credential_ids=credential_ids[workspace.id],
                plugin_ids=persisted_plugin_ids[workspace.id],
                credential_sync_status=update.credential_sync_status,
                credential_sync_detail=update.credential_sync_detail,
                credentials_present=bool(workspace.credentials_present),
                qemu_vcpus=workspace.qemu_vcpus,
                qemu_memory_mb=workspace.qemu_memory_mb,
                qemu_disk_size_gb=workspace.qemu_disk_size_gb,
                desktop_width=workspace.desktop_width,
                desktop_height=workspace.desktop_height,
            ),
        )
    except NotFoundError as e:
        return error_status(404, e)
    except ConflictError as e:
        return error_status(409, e)
    except ValueError as e:
        return Status(400, ErrorOut(detail=str(e), code="validation_error"))


@workspace_router.post(
    "/{workspace_id}/stop/",
    response={202: TaskOut, 403: ErrorOut, 404: ErrorOut, 409: ErrorOut},
    summary="Stop a workspace",
)
async def stop_workspace(request: HttpRequest, workspace_id: uuid.UUID):
    """Stop a running workspace."""
    if not check_api_key_permission(request, APIKeyPermission.WORKSPACES_STOP):
        return api_key_permission_denied(APIKeyPermission.WORKSPACES_STOP.value)
    org_id = get_organization_id(request)
    service = get_runner_service()
    try:
        await get_owned_workspace_async(request, org_id, workspace_id)

        task = await service.workspace_lifecycle.stop_workspace(workspace_id)
        return Status(202, task)
    except NotFoundError as e:
        return error_status(404, e)
    except ConflictError as e:
        return error_status(409, e)


@workspace_router.post(
    "/{workspace_id}/resume/",
    response={202: TaskOut, 403: ErrorOut, 404: ErrorOut, 409: ErrorOut},
    summary="Resume a workspace",
)
async def resume_workspace(request: HttpRequest, workspace_id: uuid.UUID):
    """Resume a stopped workspace."""
    if not check_api_key_permission(request, APIKeyPermission.WORKSPACES_RESUME):
        return api_key_permission_denied(APIKeyPermission.WORKSPACES_RESUME.value)
    org_id = get_organization_id(request)
    service = get_runner_service()
    try:
        await get_owned_workspace_async(request, org_id, workspace_id)

        task = await service.workspace_lifecycle.resume_workspace(workspace_id)
        return Status(202, task)
    except NotFoundError as e:
        return error_status(404, e)
    except ConflictError as e:
        return error_status(409, e)


@workspace_router.delete(
    "/{workspace_id}/",
    response={202: TaskOut, 403: ErrorOut, 404: ErrorOut, 409: ErrorOut},
    summary="Remove a workspace",
)
async def remove_workspace(request: HttpRequest, workspace_id: uuid.UUID):
    """Remove a workspace and its container."""
    if not check_api_key_permission(request, APIKeyPermission.WORKSPACES_DELETE):
        return api_key_permission_denied(APIKeyPermission.WORKSPACES_DELETE.value)
    org_id = get_organization_id(request)
    service = get_runner_service()
    try:
        await get_owned_workspace_async(request, org_id, workspace_id)

        task = await service.workspace_lifecycle.remove_workspace(workspace_id)
        return Status(202, task)
    except NotFoundError as e:
        return error_status(404, e)
    except ConflictError as e:
        return error_status(409, e)


@workspace_router.post(
    "/{workspace_id}/recreate/",
    response={202: WorkspaceRecreateOut, 403: ErrorOut, 404: ErrorOut, 409: ErrorOut},
    summary="Reset or update a workspace (all workspace-only data is lost)",
)
async def recreate_workspace(
    request: HttpRequest, workspace_id: uuid.UUID, payload: WorkspaceRecreateIn
):
    """Recreate the workspace on its own version (reset) or the latest (update).

    The workspace keeps its id, chats, credentials, plugins and schedules.
    Requires the delete permission because workspace data is destroyed.
    """
    if not check_api_key_permission(request, APIKeyPermission.WORKSPACES_DELETE):
        return api_key_permission_denied(APIKeyPermission.WORKSPACES_DELETE.value)
    org_id = get_organization_id(request)
    service = get_runner_service()
    try:
        await get_owned_workspace_async(request, org_id, workspace_id)
        workspace, task = await service.workspace_lifecycle.recreate_workspace(
            workspace_id,
            payload.image_id,
            user=request.user,
            organization_id=org_id,
        )
        return Status(
            202,
            WorkspaceRecreateOut(
                workspace_id=workspace.id,
                task_id=task.id,
                active_operation=_operation(workspace.active_operation),
            ),
        )
    except NotFoundError as e:
        return error_status(404, e)
    except RunnerOfflineError as e:
        return Status(409, ErrorOut(detail=str(e), code="runner_offline"))
    except ConflictError as e:
        return error_status(409, e)
