"""Workspace listing, creation, settings and lifecycle actions."""

from __future__ import annotations

import uuid
from collections.abc import Awaitable, Callable

from asgiref.sync import sync_to_async
from django.http import HttpRequest
from ninja import Router, Status

from apps.accounts.api_auth import authenticated_user, check_api_key_permission
from apps.accounts.models import APIKeyPermission
from apps.credentials.services.credentials import CredentialSvc
from apps.organizations.services import OrganizationService
from apps.plugins.services.workspace_selection import WorkspacePluginService
from apps.runners.exceptions import RunnerOfflineError, WorkspaceOwnerRequiredError
from apps.runners.models.workspaces import Task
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
from apps.runners.services.domains.workspace_lifecycle import (
    WorkspaceEdit,
    WorkspaceLifecycleService,
)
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
from common.workspace_sharing import WorkspaceAccess, WorkspaceSharing

from .common import (
    Answer,
    get_workspace_with,
    get_workspace_with_async,
    require_org_membership_async,
    service_error,
    validation_error,
)

#: A lifecycle step a workspace route starts for a workspace the caller manages.
LifecycleStep = Callable[[WorkspaceLifecycleService, uuid.UUID], Awaitable[Task]]

workspace_router = Router(tags=["workspaces"])


def _operation(value: str | None) -> WorkspaceOperation | None:
    """Return a stored blocking operation as its contract value."""
    return WorkspaceOperation(value) if value else None


async def _start_step(
    request: HttpRequest, workspace_id: uuid.UUID, step: LifecycleStep
) -> Answer[Task]:
    """Start *step* on a workspace the caller manages and answer its task."""
    org_id = get_organization_id(request)
    lifecycle = get_runner_service().workspace_lifecycle
    try:
        await get_workspace_with_async(
            request, org_id, workspace_id, WorkspaceAccess.MANAGE
        )
        return Status(202, await step(lifecycle, workspace_id))
    except (NotFoundError, ConflictError) as e:
        return service_error(e)


@workspace_router.get(
    "/", response={200: list[WorkspaceOut], 403: ErrorOut}, summary="List workspaces"
)
def list_workspaces(
    request: HttpRequest, runner_id: uuid.UUID | None = None
) -> Answer[list[WorkspaceOut]]:
    """Return the caller's workspaces and those shared with them in the org."""
    if not check_api_key_permission(request, APIKeyPermission.WORKSPACES_READ):
        return api_key_permission_denied(APIKeyPermission.WORKSPACES_READ.value)
    org_id = get_organization_id(request)
    user = authenticated_user(request)
    OrganizationService().require_membership(user, org_id)
    workspaces = get_runner_service().runner_lifecycle.list_workspaces(
        runner_id=runner_id, organization_id=org_id, visible_to=user
    )
    reads = WorkspaceReadService()
    return Status(
        200,
        [
            WorkspaceOut(**data)
            for data in reads.describe_many(workspaces, viewer_id=user.id)
        ],
    )


def _scopes_missing(
    request: HttpRequest,
    permission: APIKeyPermission,
    *,
    plugins: object,
    credentials: bool,
) -> Status[dict[str, str]] | None:
    """Refuse keys without *permission* or the scopes of the attachments sent.

    *plugins* is truthy when the request sets plugins; the route computes the
    flags without calls so the scope check stays its first call.
    """
    if not check_api_key_permission(request, permission):
        return api_key_permission_denied(permission.value)
    if plugins and not check_api_key_permission(
        request, APIKeyPermission.PLUGINS_WRITE
    ):
        return api_key_permission_denied(APIKeyPermission.PLUGINS_WRITE.value)
    if credentials and not check_api_key_permission(
        request, APIKeyPermission.CREDENTIALS_READ
    ):
        return api_key_permission_denied(APIKeyPermission.CREDENTIALS_READ.value)
    return None


async def _provision(
    request: HttpRequest, org_id: uuid.UUID, payload: WorkspaceCreateIn
) -> WorkspaceCreateOut:
    """Dispatch a new workspace from the selected image version."""
    (
        workspace,
        task,
    ) = await get_runner_service().workspace_provisioning.create_workspace(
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
    return WorkspaceCreateOut(
        workspace_id=workspace.id,
        task_id=task.id,
        status=workspace.status,
        plugin_ids=plugin_ids[workspace.id],
    )


@workspace_router.post(
    "/",
    response={202: WorkspaceCreateOut, 403: ErrorOut, 404: ErrorOut, 409: ErrorOut},
    summary="Create a workspace",
)
async def create_workspace(
    request: HttpRequest, payload: WorkspaceCreateIn
) -> Answer[WorkspaceCreateOut]:
    """Create a workspace — dispatches async task to a runner."""
    denied = _scopes_missing(
        request,
        APIKeyPermission.WORKSPACES_CREATE,
        plugins=payload.plugin_ids,
        credentials="credential_ids" in payload.model_fields_set,
    )
    if denied is not None:
        return denied
    org_id = get_organization_id(request)
    await require_org_membership_async(request, org_id)
    try:
        return Status(202, await _provision(request, org_id, payload))
    except (NotFoundError, ConflictError) as e:
        return service_error(e)
    except ValueError as e:
        return Status(400, ErrorOut(detail=str(e), code="invalid_credentials"))
    except RuntimeError as e:
        return Status(409, ErrorOut(detail=str(e), code="runner_call_failed"))


@workspace_router.get(
    "/{workspace_id}/",
    response={200: WorkspaceOut, 403: ErrorOut, 404: ErrorOut},
)
def get_workspace(
    request: HttpRequest, workspace_id: uuid.UUID
) -> Answer[WorkspaceOut]:
    """Return workspace details."""
    if not check_api_key_permission(request, APIKeyPermission.WORKSPACES_READ):
        return api_key_permission_denied(APIKeyPermission.WORKSPACES_READ.value)
    org_id = get_organization_id(request)
    try:
        workspace = get_workspace_with(
            request, org_id, workspace_id, WorkspaceAccess.PREVIEWS
        )
        described = WorkspaceReadService().describe(
            workspace, viewer_id=authenticated_user(request).id
        )
        return Status(200, WorkspaceOut(**described))
    except NotFoundError as e:
        return error_status(404, e)


async def _apply_edit(
    request: HttpRequest,
    org_id: uuid.UUID,
    workspace_id: uuid.UUID,
    payload: WorkspaceUpdateIn,
) -> WorkspaceUpdateOut:
    """Apply a settings edit to a workspace the caller manages; describe it."""
    await get_workspace_with_async(
        request, org_id, workspace_id, WorkspaceAccess.MANAGE
    )
    update = await get_runner_service().workspace_lifecycle.update_workspace(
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
            sharing=payload.sharing,
        ),
        user=authenticated_user(request),
        organization_id=org_id,
    )
    workspace = update.workspace
    # The owner's credentials and plugins stay hidden from members.
    owner = workspace.created_by_id == authenticated_user(request).id
    persisted_plugin_ids = await sync_to_async(
        WorkspacePluginService().list_workspace_plugin_ids_many
    )([workspace.id])
    credential_ids = await sync_to_async(CredentialSvc().workspace_credential_ids_many)(
        [workspace.id]
    )
    return WorkspaceUpdateOut(
        id=workspace.id,
        name=workspace.name,
        updated_at=workspace.updated_at,
        active_operation=_operation(workspace.active_operation),
        intervention_required=workspace.intervention_required,
        lifecycle_diagnostic=workspace.lifecycle_diagnostic,
        credential_ids=credential_ids[workspace.id] if owner else [],
        plugin_ids=persisted_plugin_ids[workspace.id] if owner else [],
        credential_sync_status=update.credential_sync_status,
        credential_sync_detail=update.credential_sync_detail,
        credentials_present=workspace.credentials_present,
        qemu_vcpus=workspace.qemu_vcpus,
        qemu_memory_mb=workspace.qemu_memory_mb,
        qemu_disk_size_gb=workspace.qemu_disk_size_gb,
        desktop_width=workspace.desktop_width,
        desktop_height=workspace.desktop_height,
        sharing=WorkspaceSharing(workspace.sharing),
    )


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
) -> Answer[WorkspaceUpdateOut]:
    """Update mutable workspace metadata.

    Members who manage a shared workspace change its name, resources and
    desktop; only the owner changes sharing, credentials and plugins (403).
    """
    denied = _scopes_missing(
        request,
        APIKeyPermission.WORKSPACES_UPDATE,
        plugins=payload.plugin_ids is not None,
        credentials=payload.credential_ids is not None,
    )
    if denied is not None:
        return denied
    org_id = get_organization_id(request)
    try:
        return Status(200, await _apply_edit(request, org_id, workspace_id, payload))
    except (NotFoundError, ConflictError, WorkspaceOwnerRequiredError) as e:
        return service_error(e)
    except ValueError as e:
        return validation_error(e)


@workspace_router.post(
    "/{workspace_id}/stop/",
    response={202: TaskOut, 403: ErrorOut, 404: ErrorOut, 409: ErrorOut},
    summary="Stop a workspace",
)
async def stop_workspace(request: HttpRequest, workspace_id: uuid.UUID) -> Answer[Task]:
    """Stop a running workspace."""
    if not check_api_key_permission(request, APIKeyPermission.WORKSPACES_STOP):
        return api_key_permission_denied(APIKeyPermission.WORKSPACES_STOP.value)
    return await _start_step(
        request, workspace_id, WorkspaceLifecycleService.stop_workspace
    )


@workspace_router.post(
    "/{workspace_id}/resume/",
    response={202: TaskOut, 403: ErrorOut, 404: ErrorOut, 409: ErrorOut},
    summary="Resume a workspace",
)
async def resume_workspace(
    request: HttpRequest, workspace_id: uuid.UUID
) -> Answer[Task]:
    """Resume a stopped workspace."""
    if not check_api_key_permission(request, APIKeyPermission.WORKSPACES_RESUME):
        return api_key_permission_denied(APIKeyPermission.WORKSPACES_RESUME.value)
    return await _start_step(
        request, workspace_id, WorkspaceLifecycleService.resume_workspace
    )


@workspace_router.delete(
    "/{workspace_id}/",
    response={202: TaskOut, 403: ErrorOut, 404: ErrorOut, 409: ErrorOut},
    summary="Remove a workspace",
)
async def remove_workspace(
    request: HttpRequest, workspace_id: uuid.UUID
) -> Answer[Task]:
    """Remove a workspace and its container."""
    if not check_api_key_permission(request, APIKeyPermission.WORKSPACES_DELETE):
        return api_key_permission_denied(APIKeyPermission.WORKSPACES_DELETE.value)
    return await _start_step(
        request, workspace_id, WorkspaceLifecycleService.remove_workspace
    )


@workspace_router.post(
    "/{workspace_id}/recreate/",
    response={202: WorkspaceRecreateOut, 403: ErrorOut, 404: ErrorOut, 409: ErrorOut},
    summary="Reset or update a workspace (all workspace-only data is lost)",
)
async def recreate_workspace(
    request: HttpRequest, workspace_id: uuid.UUID, payload: WorkspaceRecreateIn
) -> Answer[WorkspaceRecreateOut]:
    """Recreate the workspace on its own version (reset) or the latest (update).

    The workspace keeps its id, chats, credentials, plugins and schedules.
    Requires the delete permission because workspace data is destroyed.
    """
    if not check_api_key_permission(request, APIKeyPermission.WORKSPACES_DELETE):
        return api_key_permission_denied(APIKeyPermission.WORKSPACES_DELETE.value)
    org_id = get_organization_id(request)
    service = get_runner_service()
    try:
        await get_workspace_with_async(
            request, org_id, workspace_id, WorkspaceAccess.MANAGE
        )
        workspace, task = await service.workspace_lifecycle.recreate_workspace(
            workspace_id,
            payload.image_id,
            user=authenticated_user(request),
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
    except RunnerOfflineError as e:
        return Status(409, ErrorOut(detail=str(e), code="runner_offline"))
    except (NotFoundError, ConflictError) as e:
        return service_error(e)
