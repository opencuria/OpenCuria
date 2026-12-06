"""Captured images, image instances from workspaces and image deletion."""

from __future__ import annotations

import uuid
from collections.abc import Callable
from typing import TypeVar

from asgiref.sync import sync_to_async
from django.http import HttpRequest
from ninja import Router, Status

from apps.accounts.api_auth import authenticated_user, check_api_key_permission
from apps.accounts.models import APIKeyPermission, User
from apps.organizations.services import OrganizationService
from apps.plugins.services.workspace_selection import WorkspacePluginService
from apps.runners.domain.deletion import DeletionGraph, DeletionTarget
from apps.runners.exceptions import RunnerOfflineError
from apps.runners.repositories.deletion import DeletionRequestView
from apps.runners.schemas.images import (
    CapturedImageOut,
    CapturedImageUpdateIn,
    DeletionGraphOut,
    DeletionRequestOut,
    ImageDeletionIn,
    ImageInstanceCreateIn,
    ImageInstanceCreateOut,
    WorkspaceFromImageInstanceIn,
    WorkspaceFromImageInstanceOut,
)
from apps.runners.services.composition import get_runner_service
from apps.runners.services.deletion import DeletionService
from apps.runners.services.domains.workspace_provisioning import Attachments
from apps.runners.services.image_versions import ImageVersionService
from common.api_errors import api_key_permission_denied
from common.exceptions import AuthenticationError, ConflictError, NotFoundError
from common.request_context import get_organization_id
from common.schemas import ErrorOut

from .common import (
    Answer,
    get_owned_workspace_async,
    require_org_membership_async,
    service_error,
)
from .image_presenters import captured_image_to_out

workspace_image_instance_router = Router(tags=["image-instances"])


image_instance_router = Router(tags=["image-instances"])

_Result = TypeVar("_Result")
#: A deletion answer: the service's result (serialized by the route's
#: schema), a service error or the missing API key scope.
DeletionAnswer = _Result | Status[ErrorOut] | Status[dict[str, str]]


def _deletion_response(
    request: HttpRequest,
    call: Callable[[DeletionService, User, uuid.UUID], _Result],
) -> DeletionAnswer[_Result]:
    """Run a deletion command for the caller once the key may delete images."""
    if not check_api_key_permission(request, APIKeyPermission.IMAGES_DELETE):
        return api_key_permission_denied(APIKeyPermission.IMAGES_DELETE.value)
    try:
        return call(
            DeletionService(), authenticated_user(request), get_organization_id(request)
        )
    except (AuthenticationError, NotFoundError, ConflictError) as exc:
        return service_error(exc)


@image_instance_router.post(
    "/deletions/preview/",
    response={200: DeletionGraphOut, 403: ErrorOut, 404: ErrorOut, 409: ErrorOut},
)
def preview_image_deletion(
    request: HttpRequest, payload: ImageDeletionIn
) -> DeletionAnswer[DeletionGraph]:
    """Read-only structural cascade preview; no retirement or tasks."""
    return _deletion_response(
        request,
        lambda service, user, org_id: service.preview(
            user, DeletionTarget(org_id, payload.target_type, payload.target_id)
        ),
    )


@image_instance_router.post(
    "/deletions/",
    response={200: DeletionRequestOut, 403: ErrorOut, 404: ErrorOut, 409: ErrorOut},
)
def request_image_deletion(
    request: HttpRequest, payload: ImageDeletionIn
) -> DeletionAnswer[DeletionRequestView]:
    """Retire now and persist deferred or exact fingerprint-approved force intent."""
    return _deletion_response(
        request,
        lambda service, user, org_id: service.request(
            user,
            DeletionTarget(org_id, payload.target_type, payload.target_id),
            mode=payload.mode,
            fingerprint=payload.fingerprint,
        ),
    )


@image_instance_router.get(
    "/deletions/",
    response={
        200: list[DeletionRequestOut],
        403: ErrorOut,
        404: ErrorOut,
        409: ErrorOut,
    },
)
def list_image_deletions(
    request: HttpRequest,
) -> DeletionAnswer[list[DeletionRequestView]]:
    """List the organization's image deletion requests visible to the caller."""
    return _deletion_response(
        request, lambda service, user, org_id: service.list(user, org_id)
    )


@image_instance_router.post(
    "/deletions/{request_id}/cancel/",
    response={200: DeletionRequestOut, 403: ErrorOut, 404: ErrorOut, 409: ErrorOut},
)
def cancel_image_deletion(
    request: HttpRequest, request_id: uuid.UUID
) -> DeletionAnswer[DeletionRequestView]:
    """Cancel a deletion request that has not started removing resources."""
    return _deletion_response(
        request,
        lambda service, user, org_id: service.cancel(user, org_id, request_id),
    )


captured_image_router = Router(tags=["captured-images"])


def _captured_image_errors(exc: NotFoundError | ConflictError) -> Status[ErrorOut]:
    """Answer a captured image error; an offline runner names itself."""
    if isinstance(exc, RunnerOfflineError):
        return Status(409, ErrorOut(detail=str(exc), code="runner_offline"))
    return service_error(exc)


@captured_image_router.get(
    "/",
    response={200: list[CapturedImageOut], 403: ErrorOut},
    summary="List the current user's captured images with versions",
)
def list_captured_images(request: HttpRequest) -> Answer[list[CapturedImageOut]]:
    """List the caller's captured images with their versions."""
    if not check_api_key_permission(request, APIKeyPermission.IMAGES_READ):
        return api_key_permission_denied(APIKeyPermission.IMAGES_READ.value)
    org_id = get_organization_id(request)
    user = authenticated_user(request)
    OrganizationService().require_membership(user, org_id)
    views = ImageVersionService().list_captured_images(user, org_id)
    return Status(200, [captured_image_to_out(view) for view in views])


@captured_image_router.patch(
    "/{captured_image_id}/",
    response={200: CapturedImageOut, 403: ErrorOut, 404: ErrorOut, 409: ErrorOut},
    summary="Rename a captured image",
)
def rename_captured_image(
    request: HttpRequest, captured_image_id: uuid.UUID, payload: CapturedImageUpdateIn
) -> Answer[CapturedImageOut]:
    """Rename one of the caller's captured images."""
    if not check_api_key_permission(request, APIKeyPermission.IMAGES_CREATE):
        return api_key_permission_denied(APIKeyPermission.IMAGES_CREATE.value)
    org_id = get_organization_id(request)
    user = authenticated_user(request)
    OrganizationService().require_membership(user, org_id)
    try:
        view = ImageVersionService().rename_captured_image(
            user, org_id, captured_image_id, payload.name
        )
        return Status(200, captured_image_to_out(view))
    except (NotFoundError, ConflictError) as exc:
        return _captured_image_errors(exc)


@captured_image_router.post(
    "/{captured_image_id}/workspaces/",
    response={
        202: WorkspaceFromImageInstanceOut,
        403: ErrorOut,
        404: ErrorOut,
        409: ErrorOut,
    },
    summary="Create a workspace from the latest version of a captured image",
)
async def create_workspace_from_captured_image(
    request: HttpRequest,
    captured_image_id: uuid.UUID,
    payload: WorkspaceFromImageInstanceIn,
) -> Answer[WorkspaceFromImageInstanceOut]:
    """Create a workspace from the latest version of a captured image."""
    if not check_api_key_permission(request, APIKeyPermission.IMAGES_CLONE):
        return api_key_permission_denied(APIKeyPermission.IMAGES_CLONE.value)
    if payload.plugin_ids and not check_api_key_permission(
        request, APIKeyPermission.PLUGINS_WRITE
    ):
        return api_key_permission_denied(APIKeyPermission.PLUGINS_WRITE.value)
    org_id = get_organization_id(request)
    await require_org_membership_async(request, org_id)
    user = authenticated_user(request)
    service = get_runner_service()
    try:
        latest = await sync_to_async(ImageVersionService().latest_captured_version)(
            user, org_id, captured_image_id
        )
        provisioning = service.workspace_provisioning
        workspace, task = await provisioning.create_workspace_from_image_instance(
            latest.id,
            name=payload.name,
            attachments=Attachments(payload.credential_ids, payload.plugin_ids),
            user=user,
            organization_id=org_id,
        )
        plugin_ids = await sync_to_async(
            WorkspacePluginService().list_workspace_plugin_ids_many
        )([workspace.id])
        return Status(
            202,
            WorkspaceFromImageInstanceOut(
                workspace_id=workspace.id,
                task_id=task.id,
                status=workspace.status,
                plugin_ids=plugin_ids[workspace.id],
            ),
        )
    except (NotFoundError, ConflictError) as exc:
        return _captured_image_errors(exc)


@workspace_image_instance_router.post(
    "/{workspace_id}/image-instances/",
    response={202: ImageInstanceCreateOut, 403: ErrorOut, 404: ErrorOut, 409: ErrorOut},
    summary="Capture an image instance from a workspace",
)
async def create_workspace_image_instance(
    request: HttpRequest, workspace_id: uuid.UUID, payload: ImageInstanceCreateIn
) -> Answer[ImageInstanceCreateOut]:
    """Capture an image instance from a workspace."""
    if not check_api_key_permission(request, APIKeyPermission.IMAGES_CREATE):
        return api_key_permission_denied(APIKeyPermission.IMAGES_CREATE.value)
    org_id = get_organization_id(request)
    service = get_runner_service()
    try:
        await get_owned_workspace_async(request, org_id, workspace_id)
        workspace, task = await service.image_lifecycle.create_image_instance(
            workspace_id=workspace_id,
            name=payload.name,
            organization_id=org_id,
            captured_image_id=payload.captured_image_id,
            message=payload.message,
        )
        return Status(
            202, ImageInstanceCreateOut(task_id=task.id, workspace_id=workspace.id)
        )
    except ConflictError as e:
        return Status(409, ErrorOut(detail=e.message, code="conflict"))
    except NotFoundError as e:
        return Status(404, ErrorOut(detail=e.message, code="not_found"))
    except ValueError as e:
        return Status(404, ErrorOut(detail=str(e), code="not_found"))
